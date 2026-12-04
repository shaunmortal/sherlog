"""Cases in the OpenTelemetry parquet layout (OPS-Lite and the RCABench FSE'26 benchmark: per case env.json and
normal_/abnormal_ {metrics, traces, logs}.parquet) as sherlog-incident/1 documents, blind.

    python -I scripts/benchmark/otel_convert.py docs CASES_DIR OUT_DIR [PREFIX]     # telemetry and env.json only
    python -I scripts/benchmark/otel_convert.py labels CASES_DIR RUNS_DIR [PREFIX]  # ids.json + answers.jsonl

Case directories are named after their fault, so every case gets an anonymised id (`<prefix>-0001`, by sorted name)
and the documents never carry a name. `docs` reads nothing but the telemetry and the window (env.json); `labels`
reads the ground truth (manifest.jsonl's root_services, else injection.json's ground_truth.service) and writes it,
with the id map, next to the run records, away from the documents.

The window: 120 ticks of 5 s with the fault's start (ABNORMAL_START) at tick 60, as for RCAEval. Per service:
latency_ms (p90 of its own server spans), error_rate and workload (its server spans per tick, the share with an
Error status), cpu (container.cpu.usage), mem (container.memory.working_set, MB), unready (1 - k8s.container.ready)
and restarts (k8s.container.restarts). The call graph comes from the spans of the normal window only, plus a naming
rule for datastores (mongodb-geo is geo's); WARN and ERROR log lines keep their stated level.
"""
from __future__ import annotations

import json
import math
import random
import re
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
import adapter  # noqa: E402
import byo  # noqa: E402
import sim  # noqa: E402

TICKS, TICK = sim.WINDOW_TICKS, sim.TICK_SECONDS
NS = 1e9
METRICS = ("latency_ms", "error_rate", "workload", "cpu", "mem", "unready", "restarts")
STORE = re.compile(r"(?:mongodb|memcached|mysql|redis|postgres|postgresql|valkey|cassandra)-(.+?)(?:-\d+)?")


def window_start(case: Path) -> int:
    env = json.loads((case / "env.json").read_text())
    return adapter.window_start(int(env["ABNORMAL_START"]))


def _read(case: Path, kind: str, columns: list[str]) -> pd.DataFrame:
    """Both windows of one kind of telemetry, with `t` in unix seconds."""
    parts = []
    for window in ("normal", "abnormal"):
        path = case / f"{window}_{kind}.parquet"
        if path.exists():
            frame = pd.read_parquet(path)
            parts.append(frame[[c for c in columns if c in frame.columns]])
    if not parts:
        return pd.DataFrame(columns=[*columns, "t"])
    out = pd.concat(parts, ignore_index=True)
    return out.assign(t=out["time"].astype("int64") / NS)


def _ticks(t: pd.Series, start: int) -> pd.Series:
    return ((t - start) // TICK).astype(int)


def _hold(values: dict[int, float]) -> list[float] | None:
    """120 readings from {tick: value}: a tick with none holds the previous (the first take the first)."""
    if not values:
        return None
    first = values[min(values)]
    out, last = [], first
    for k in range(TICKS):
        last = values.get(k, last)
        out.append(last)
    return out


def trace_series(spans: pd.DataFrame, start: int) -> dict[str, dict[str, list[float]]]:
    """Per service, from its own server spans (all its spans if it has no server span): p90 latency, the share of
    spans with an Error status, and spans per tick."""
    out: dict[str, dict[str, list[float]]] = {}
    if spans.empty:
        return out
    spans = spans.assign(k=_ticks(spans["t"], start))
    spans = spans[(spans.k >= 0) & (spans.k < TICKS)]
    for raw, own in spans.groupby("service_name"):
        server = own[own["attr.span_kind"] == "Server"]
        own = server if len(server) else own
        by_tick = own.groupby("k")
        latency = _hold({int(k): max(0.1, float(v) / 1e6) for k, v in by_tick["duration"].quantile(0.9).items()})
        failed = (own["attr.status_code"] == "Error").groupby(own["k"]).mean()
        counts = by_tick.size()
        series = {"latency_ms": latency,
                  "error_rate": [float(failed.get(k, 0.0)) for k in range(TICKS)],
                  "workload": [float(counts.get(k, 0)) for k in range(TICKS)]}
        out[adapter.service_name(str(raw))] = {m: v for m, v in series.items() if v is not None}
    return out


def pod_owner(pod: str, services: list[str]) -> str | None:
    """'geo-5b47689f6c-g7w99' -> 'geo': the longest service name the pod's name starts with."""
    found = [s for s in services if pod.startswith(f"{s}-")]
    return max(found, key=len) if found else None


def metric_series(rows: pd.DataFrame, start: int) -> dict[str, dict[str, list[float]]]:
    """cpu, mem, unready and restarts per service, averaged per tick (rows named by pod are given their service)."""
    out: dict[str, dict[str, list[float]]] = {}
    if rows.empty:
        return out
    rows = rows.assign(k=_ticks(rows["t"], start))
    rows = rows[(rows.k >= 0) & (rows.k < TICKS)]
    named = sorted({str(s) for s in rows["service_name"].dropna().unique() if str(s)})
    pods = rows["attr.k8s.pod.name"].fillna("").astype(str) if "attr.k8s.pod.name" in rows else pd.Series("", rows.index)
    owner = rows["service_name"].fillna("").astype(str)
    owner = owner.where(owner != "", pods.map(lambda p: pod_owner(p, named) or ""))
    rows = rows.assign(owner=owner)
    wanted = {"container.cpu.usage": ("cpu", 1.0), "container.memory.working_set": ("mem", 1e-6),
              "k8s.container.ready": ("unready", None), "k8s.container.restarts": ("restarts", 1.0)}
    for metric, (name, scale) in wanted.items():
        part = rows[(rows["metric"] == metric) & (rows["owner"] != "")]
        for raw, own in part.groupby("owner"):
            values = own.groupby("k")["value"].mean()
            ticks = {int(k): (1.0 - float(v)) if scale is None else float(v) * scale for k, v in values.items()
                     if math.isfinite(float(v))}
            held = _hold(ticks)
            if held is not None:
                out.setdefault(adapter.service_name(raw), {})[name] = held
    return out


def calls_of(spans: pd.DataFrame, start: int, services: tuple[str, ...]) -> dict[str, list[str]]:
    """Caller -> callees from the spans that started before the fault, plus each datastore's owner by name."""
    before = spans[spans["t"] < start + sim.BASELINE_TICKS * TICK] if len(spans) else spans
    rows = list(zip(before["span_id"].astype(str), before["parent_span_id"].fillna("").astype(str),
                    before["service_name"].astype(str)))
    traced = adapter.calls_from_spans(rows, services)
    stores: dict[str, set[str]] = {s: set() for s in services}
    for store in services:
        m = STORE.fullmatch(store)
        if m and m.group(1) in services and m.group(1) != store:
            stores[m.group(1)].add(store)
    return adapter.merge(traced, stores)


def log_lines(rows: list[tuple[float, str, str]], services: tuple[str, ...], start: int) -> list[dict]:
    """The adapter's WARN and ERROR lines, every one in the window (no allowance yet), oldest first."""
    known, out = set(services), []
    for t, writer, text in sorted(rows, key=lambda r: r[0]):
        k, writer = int((t - start) // TICK), adapter.service_name(writer)
        flat = " ".join(str(text).split())[:byo.MAX_LOG_CHARS]
        if 0 <= k < TICKS and writer in known and flat and (level := adapter.level_of(flat)) != "INFO":
            out.append({"tick": k, "service": writer, "level": level, "text": flat})
    return out


def log_rows(logs: pd.DataFrame) -> list[tuple[float, str, str]]:
    """(time, writer, 'LEVEL message'): the stated level leads, so the adapter's level rules read it as stated."""
    if logs.empty:
        return []
    level = logs["level"].fillna("").astype(str).str.upper().replace({"WARNING": "WARN"})
    text = level + " " + logs["message"].fillna("").astype(str)
    return list(zip(logs["t"].tolist(), logs["service_name"].fillna("").astype(str).tolist(), text.tolist()))


def convert(case: Path) -> tuple[dict, dict]:
    start = window_start(case)
    spans = _read(case, "traces", ["time", "span_id", "parent_span_id", "service_name", "duration",
                                   "attr.span_kind", "attr.status_code"])
    rows = _read(case, "metrics", ["time", "metric", "value", "service_name", "attr.k8s.pod.name"])
    logs = _read(case, "logs", ["time", "level", "service_name", "message"])
    series: dict[str, dict[str, list[float]]] = {}
    for part in (metric_series(rows, start), trace_series(spans, start)):
        for service, metrics in part.items():
            series.setdefault(service, {}).update(metrics)
    clamped = {s: {m: [adapter._clamp(m, float(f"{v:.6g}")) for v in series[s][m]] for m in METRICS if m in series[s]}
               for s in sorted(series)}
    services = tuple(clamped)
    calls = calls_of(spans, start, services)
    doc = {"format": byo.FORMAT, "tick_seconds": TICK,
           "calls": {s: [c for c in calls.get(s, []) if c in clamped] for s in services},
           "metrics": [m for m in METRICS if any(m in clamped[s] for s in services)],
           "series": clamped, "logs": []}
    # these systems log warnings all through the healthy window, so the allowance keeps the lines nearest the
    # agent's cut-off (its alarm + 4 ticks, found from the metrics alone), not the earliest
    now = byo.to_incident(byo.IncidentDoc.model_validate(doc)).now
    lines = [line for line in log_lines(log_rows(logs), services, start) if line["tick"] <= now]
    doc = {**doc, "logs": lines[-byo.MAX_LOG_LINES:]}
    inc = byo.to_incident(byo.IncidentDoc.model_validate(doc))  # the upload checks, unchanged
    stats = {"services": len(services), "series": sum(len(m) for m in clamped.values()),
             "calls": sum(len(c) for c in doc["calls"].values()), "log_lines": len(doc["logs"]),
             "alarm": inc.alarm, "now": inc.now}
    return doc, stats


def case_dirs(cases: Path) -> list[Path]:
    return sorted(p for p in cases.iterdir() if (p / "env.json").exists())


def ids_for(names: list[str], prefix: str) -> dict[str, str]:
    return {name: f"{prefix}-{i:04d}" for i, name in enumerate(sorted(names), 1)}


DEV_PER_SYSTEM = 5
SEED = 2026


def write_split(ids: dict[str, str], systems: dict[str, str], out: Path, also_dev: tuple[str, ...] = ()) -> None:
    """A dev set chosen before any model runs: per system, DEV_PER_SYSTEM cases in a seeded order of their ids,
    plus any case looked at while the converter was written (`also_dev`); the rest is the test set. Only the
    system's name is read, never a label. An existing split is never rewritten."""
    if (out / "split.json").exists():
        return
    rng = random.Random(SEED)
    dev = {ids[n] for n in also_dev if n in ids}
    for system in sorted(set(systems.values())):
        pool = sorted(ids[n] for n in ids if systems.get(n) == system)
        rng.shuffle(pool)
        dev |= set(pool[:DEV_PER_SYSTEM])
    (out / "split.json").write_text(json.dumps({"dev": sorted(dev), "test": sorted(set(ids.values()) - dev)}) + "\n")


def write_labels(cases: list[Path], ids: dict[str, str], out: Path, manifest: Path) -> None:
    roots, systems = {}, {}
    if manifest.exists():
        rows = list(map(json.loads, manifest.read_text().splitlines()))
        roots = {r["name"]: r["root_services"] for r in rows}
        systems = {r["name"]: r["system"] for r in rows}
    # the one case read while the converter was written (its telemetry and its manifest line) goes to dev
    write_split(ids, systems, out, also_dev=("batch-01KQHDBB5Y8K69Z13G7VSWG9FS",))
    with (out / "answers.jsonl").open("w") as f:
        for case in cases:
            truth = roots.get(case.name)
            if truth is None:
                gt = json.loads((case / "injection.json").read_text()).get("ground_truth") or {}
                truth = gt.get("service") or []
                truth = [truth] if isinstance(truth, str) else truth
            f.write(json.dumps({"case_id": ids[case.name],
                                "services": sorted({adapter.service_name(s) for s in truth})}) + "\n")
    (out / "ids.json").write_text(json.dumps(ids, indent=1))


def convert_into(case: Path, case_id: str, out: Path) -> None:
    """One case's document into OUT/<case id>.json and a line in OUT/stats.jsonl (an error line if refused)."""
    target = out / f"{case_id}.json"
    if target.exists():
        return
    try:
        doc, stats = convert(case)
        target.write_text(json.dumps(doc, separators=(",", ":")))
        line = {"case_id": case_id, **stats}
    except Exception as e:  # noqa: BLE001  (a case the upload checks refuse is recorded, not fatal)
        line = {"case_id": case_id, "error": f"{type(e).__name__}: {e}"[:300]}
    with (out / "stats.jsonl").open("a") as log:
        log.write(json.dumps(line) + "\n")


def main() -> None:
    mode, cases_dir, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    prefix = sys.argv[4] if len(sys.argv) > 4 else "ops"
    cases = case_dirs(cases_dir)
    ids = ids_for([c.name for c in cases], prefix)
    out.mkdir(parents=True, exist_ok=True)
    if mode == "labels":
        write_labels(cases, ids, out, cases_dir.parent / "manifest.jsonl")
        print(f"{len(cases)} labels -> {out}")
        return
    for case in cases:
        convert_into(case, ids[case.name], out)


if __name__ == "__main__":
    main()
