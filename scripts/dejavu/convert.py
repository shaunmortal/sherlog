"""Convert the DejaVu datasets (FSE 2022; zenodo.org/records/6955909, CC BY 4.0) into Sherlog incident documents.

    uv run --no-project --with pyyaml --with pandas --with-requirements requirements.txt \\
        python -I scripts/dejavu/convert.py DATA_DIR OUT_DIR [--system A1|B]

DATA_DIR holds the unpacked archives (A1/A1/ and B/B/: faults.csv, metrics.csv, graph.yml). Systems A and B are
the production systems of a large ISP and a commercial bank, with faults injected by their engineers (see the
paper); the *.pkl files in the archives are never opened. Per fault, OUT_DIR/<system>/<id>.json is one document,
checked by the same validator as POST /api/triage, and OUT_DIR/<system>/answers.jsonl keeps the labels apart.

The window is 120 ticks of one DejaVu sample (60 s) each, placed as the real-outage converter places it: the fault
lands on the first tick after the 60-tick baseline. A document has one vocabulary of at most 10 metric names, so
each component's metrics are grouped into the ten categories below by name; per component and category, the one
that moved most against the window's own baseline stands for the group. That choice never reads the label.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import byo  # noqa: E402
import sim  # noqa: E402

TICK = 60                                   # one DejaVu sample
TICKS, BASELINE = sim.WINDOW_TICKS, sim.BASELINE_TICKS
# category -> name pattern, first match wins; ordered so "cost" is latency before "count" is traffic
CATEGORIES = (
    ("latency", r"\bcost\b|\bmrt\b|response ?time|await|dbtime|svctm|runningtime"),
    ("success", r"succ|\brr\b|\bsr\b|abort|error|fail|hang|avail|ping|state"),
    ("traffic", r"\bcount\b|\bcnt\b|per sec|tps|qps|\bcom\b|request|exec|login|call"),
    ("threads", r"thread|process|\bproc\b"),
    ("sessions", r"session|\bacs\b|\baws\b|conn|client"),
    ("memory", r"mem|heap|swap|buffer|cache|fgc|gc\b|jvm"),
    ("cpu", r"cpu"),
    ("disk", r"disk|dsk|\bio\b|iowait|wio|filesystem|\bfs|inode|dbfile|asm|tb\b"),
    ("network", r"net|bytes|packet|tcp|\brx|\btx|ntp"),
    ("load", r"load"),
)
METRICS = tuple(c for c, _ in CATEGORIES)


def category(metric: str) -> str | None:
    words = re.sub(r"[^a-z0-9]+", " ", metric.lower())
    return next((c for c, pattern in CATEGORIES if re.search(pattern, words)), None)


def service_name(component: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", component.lower()).strip("-")


def read_faults(path: Path) -> list[dict]:
    """(id, unix time, root-cause component) per fault, in file order."""
    faults = []
    for i, row in enumerate(csv.DictReader(path.open())):
        faults.append({"id": f"{path.parent.name.lower()}-{i:04d}", "time": int(float(row["timestamp"])),
                       "root": row["root_cause_node"].split()[0]})
    return faults


def read_calls(path: Path) -> dict[str, set[str]]:
    """component -> components it depends on. System A: call edges (src calls dst), and a container on its host.
    System B: its class-level Dependency edges, applied to every instance of each class (Instantiate edges); the
    service bus OSB stands for the business services its metrics are named after."""
    graph = yaml.safe_load(path.open())
    instances: dict[str, list[str]] = defaultdict(list)
    for node in graph:
        if node.get("class") == "node" and node.get("id") == "OSB":
            instances["OSB"] = sorted({m.split("##")[0] for m in node.get("metrics") or []})
    for edge in graph:
        if edge.get("class") == "edge" and edge.get("type") == "Instantiate":
            instances[edge["src"]].append(edge["dst"])
    calls: dict[str, set[str]] = defaultdict(set)
    for edge in graph:
        if edge.get("class") != "edge":
            continue
        params = edge.get("params") or {}
        if edge.get("type") == "call" and "src" in params:
            pairs = list(zip(params["src"], params["dst"]))
        elif edge.get("type") == "deployment" and "docker" in params and "os" in params:
            pairs = list(zip(params["docker"], params["os"]))
        elif edge.get("type") == "Dependency":
            pairs = [(a, b) for a in instances.get(edge["src"]) or [edge["src"]]
                     for b in instances.get(edge["dst"]) or [edge["dst"]]]
        else:
            continue
        for src, dst in pairs:
            calls[service_name(src)].add(service_name(dst))
    return calls


def read_metrics(path: Path, windows: list[tuple[int, int]]) -> pd.DataFrame:
    """The rows inside some fault's window (the file is large): name, unix minute, value."""
    merged: list[list[int]] = []
    for a, b in sorted(windows):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    kept = []
    for chunk in pd.read_csv(path, usecols=["name", "timestamp", "value"], chunksize=2_000_000):
        minute = chunk["timestamp"].astype("int64") // TICK * TICK
        inside = np.zeros(len(chunk), dtype=bool)
        for a, b in merged:
            inside |= ((minute >= a) & (minute < b)).to_numpy()
        part = pd.DataFrame({"name": chunk["name"][inside], "minute": minute[inside],
                             "value": pd.to_numeric(chunk["value"][inside], errors="coerce").astype("float64")})
        kept.append(part[np.isfinite(part["value"])])
    rows = pd.concat(kept, ignore_index=True)
    rows["name"] = rows["name"].astype("category")
    return rows


def window_of(rows: pd.DataFrame, start: int, end: int) -> dict[str, dict[str, dict[int, float]]]:
    """component -> metric -> {unix minute: value} for one window."""
    part = rows[(rows["minute"] >= start) & (rows["minute"] < end)]
    out: dict[str, dict[str, dict[int, float]]] = defaultdict(dict)
    for name, group in part.groupby("name", observed=True):
        component, _, metric = str(name).partition("##")
        out[component][metric] = dict(zip(group["minute"].tolist(), group["value"].tolist()))
    return out


def grid(points: dict[int, float], start: int) -> list[float] | None:
    """The window's 120 readings: a missing one holds the last; None if more than half are missing."""
    raw = [points.get(start + k * TICK) for k in range(TICKS)]
    if sum(v is None for v in raw) > TICKS // 2:
        return None
    last = next(v for v in raw if v is not None)
    values = []
    for v in raw:
        last = last if v is None else v
        values.append(last)
    return values


def moved(values: list[float]) -> float:
    """How far the window's later half strays from its own baseline, in baseline standard deviations."""
    base = values[:BASELINE]
    mean = sum(base) / len(base)
    std = math.sqrt(sum((v - mean) ** 2 for v in base) / len(base))
    scale = max(std, abs(mean) * 0.01, 1e-9)
    return max(abs(v - mean) / scale for v in values[BASELINE:])


def document(fault: dict, metrics: dict, calls: dict[str, set[str]]) -> dict | None:
    """One fault's window as a sherlog-incident/1 document, or None if fewer than two components have data."""
    start = fault["time"] - BASELINE * TICK
    series: dict[str, dict[str, list[float]]] = {}
    for component, by_metric in sorted(metrics.items()):
        best: dict[str, tuple[float, list[float]]] = {}
        for metric, points in by_metric.items():
            group = category(metric)
            values = grid(points, start) if group else None
            if values is None:
                continue
            score = moved(values)
            if group not in best or score > best[group][0]:
                best[group] = (score, values)
        if best:
            series[service_name(component)] = {g: [round(v, 6) for v in vals] for g, (_, vals) in best.items()}
    if len(series) < byo.MIN_SERVICES:
        return None
    graph = {s: sorted(calls.get(s, set()) & set(series)) for s in series}
    return {"format": byo.FORMAT, "tick_seconds": sim.TICK_SECONDS, "calls": graph,
            "metrics": [m for m in METRICS if any(m in v for v in series.values())], "series": series, "logs": []}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("data", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--system", choices=("A1", "B"), default="A1")
    args = parser.parse_args()
    base = args.data / args.system / args.system
    faults, calls = read_faults(base / "faults.csv"), read_calls(base / "graph.yml")
    spans = [(f["time"] - BASELINE * TICK, f["time"] + (TICKS - BASELINE) * TICK) for f in faults]
    print(f"{args.system}: {len(faults)} faults; reading metrics…", flush=True)
    rows = read_metrics(base / "metrics.csv", spans)
    out = args.out / args.system
    out.mkdir(parents=True, exist_ok=True)
    answers = []
    for fault, (start, end) in zip(faults, spans):
        doc = document(fault, window_of(rows, start, end), calls)
        if doc is None:
            continue
        byo.IncidentDoc.model_validate_json(json.dumps(doc))  # the server's own checks
        (out / f"{fault['id']}.json").write_text(json.dumps(doc))
        answers.append({"case_id": fault["id"], "service": service_name(fault["root"]), "time": fault["time"]})
    (out / "answers.jsonl").write_text("".join(json.dumps(a) + "\n" for a in answers))
    print(f"{args.system}: {len(answers)} of {len(faults)} documents written to {out}")


if __name__ == "__main__":
    main()
