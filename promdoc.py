"""Prometheus query_range answers to a Sherlog incident document: the conversion shared by
scripts/prom_to_sherlog.py (files a team exported) and connect.py (Sherlog querying the team's Prometheus itself).
The 10 minutes up to the newest sample (or `end`) become 120 ticks of 5 s; a single missing reading is filled with
a straight line, longer gaps are refused rather than invented."""
from __future__ import annotations

import bisect
import math
from datetime import datetime, timezone

import byo
import sim

# Only one missing reading in a row is ever filled: the alarm needs three abnormal readings in a row, and two
# invented ones beside a single real spike could fake that.
MAX_GAP_SECONDS = 2 * sim.TICK_SECONDS  # between two samples
MAX_EDGE_SECONDS = sim.TICK_SECONDS     # before the first sample or after the last, where the nearest is held
METRIC_LABEL = "metric"

Points = list[tuple[float, float]]


def _when(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%H:%M:%S UTC")


def load_matrix(answer: dict, metric: str | None, service_label: str, rename: dict[str, str],
                services: tuple[str, ...] | None = sim.SERVICES) -> dict[tuple[str, str], Points]:
    """(service, metric) -> its samples in time order, from one query_range answer. NaN and Inf samples are
    dropped, so they become gaps. `services` None takes every service the answer holds."""
    data = answer.get("data") or {}
    if answer.get("status") != "success" or data.get("resultType") != "matrix":
        raise ValueError('expected a successful query_range answer with resultType "matrix"')
    out: dict[tuple[str, str], Points] = {}
    for result in data.get("result", []):
        labels = result.get("metric", {})
        raw = labels.get(service_label)
        if raw is None:
            raise ValueError(f"series {labels} has no {service_label!r} label: aggregate by it, e.g. "
                             f"sum by ({service_label}) (...)")
        service, name = rename.get(raw, raw), metric or labels.get(METRIC_LABEL)
        if services is not None and service not in services:
            fix = ("add it to --calls, rename it with --map OLD=NEW" if services != sim.SERVICES else
                   f"map it onto one of {', '.join(sim.SERVICES)} with --map OLD=NEW, give your own call graph "
                   "with --calls")
            raise ValueError(f"series {labels} has service {service!r} (label {service_label!r}); {fix}, or leave it "
                             "out of the query")
        if name not in sim.METRICS:
            raise ValueError(f"series {labels} has metric {name!r}; give the file as METRIC=FILE or set a "
                             f"{METRIC_LABEL!r} label to one of {', '.join(sim.METRICS)}")
        if (service, name) in out:
            raise ValueError(f"two series for {service} {name}: aggregate them in the query, e.g. "
                             f"avg by ({service_label}) (...)")
        points = sorted((float(t), float(v)) for t, v in result.get("values", []) if math.isfinite(float(v)))
        if not points:
            raise ValueError(f"{service} {name} has no finite samples")
        out[(service, name)] = points
    return out


def resample(points: Points, ticks: list[float], where: str) -> list[float]:
    """The value at every tick: the sample taken then, else a straight line between the samples around it, else
    the nearest one at the window's edge. More than one missing reading in a row is refused."""
    times = [t for t, _ in points]
    out = []
    for tick in ticks:
        i = bisect.bisect_right(times, tick)
        before, after = (points[i - 1] if i else None), (points[i] if i < len(points) else None)
        if before and before[0] == tick:
            out.append(before[1])
            continue
        start = before[0] if before else tick
        end = after[0] if after else tick
        if end - start > (MAX_GAP_SECONDS if before and after else MAX_EDGE_SECONDS):
            raise ValueError(f"{where} has no samples from {_when(start)} to {_when(end)} ({end - start:.0f} s); only "
                             f"one missing reading is filled, so query with step={sim.TICK_SECONDS}s")
        if before and after:
            out.append(before[1] + (after[1] - before[1]) * (tick - start) / (end - start))
        else:
            out.append((before or after)[1])
    return out


def _clamp(metric: str, value: float) -> float:
    """Into the metric's limits, as the simulator's own monitoring does (no latency below 0.1 ms, say)."""
    lo, hi = sim.LIMITS[metric]
    return max(lo, value) if hi is None else min(hi, max(lo, value))


def convert(series: dict[tuple[str, str], Points], end: float | None = None,
            calls: dict[str, list[str]] | None = None) -> dict:
    """The incident document for the 10 minutes up to `end` (default: the newest sample), over the services of
    `calls`, the team's own call graph, or else the shop's."""
    services = byo.services_of(calls)
    missing = [f"{s} {m}" for s in services for m in sim.METRICS if (s, m) not in series]
    if missing:
        raise ValueError(f"no data for {len(missing)} series: {', '.join(missing)}")
    end = max(points[-1][0] for points in series.values()) if end is None else end
    ticks = [end - (sim.WINDOW_TICKS - 1 - k) * sim.TICK_SECONDS for k in range(sim.WINDOW_TICKS)]
    doc = {
        "format": byo.FORMAT,
        "tick_seconds": sim.TICK_SECONDS,
        **({} if calls is None else {"calls": calls}),
        "series": {s: {m: [_clamp(m, v) for v in resample(series[(s, m)], ticks, f"{s} {m}")] for m in sim.METRICS}
                   for s in services},
        "logs": [],
    }
    byo.IncidentDoc.model_validate(doc)  # the same checks the server runs, so a written file is always accepted
    return doc
