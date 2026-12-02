"""Turn Prometheus query_range answers into a Sherlog incident document (see docs/bring-your-own.md).

    python scripts/prom_to_sherlog.py latency_ms=latency.json error_rate=errors.json \\
        cpu_pct=cpu.json memory_mb=memory.json --map cartservice=cart -o incident.json
    python scripts/prom_to_sherlog.py all.json --service-label app -o incident.json
    python scripts/prom_to_sherlog.py all.json --calls calls.json -o incident.json

A METRIC=FILE input holds one Sherlog metric; in a bare FILE every series says which metric it is in a "metric"
label (add one with label_replace). The 10 minutes up to the newest sample (or --end) become 120 ticks of 5 s;
a single missing reading is filled with a straight line, longer gaps are refused rather than invented.
--calls gives your own call graph, {"service": ["services it calls"], ...}; without it the services must be the
shop's 11.
"""
from __future__ import annotations

import argparse
import bisect
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # byo and sim live at the repository root
import byo  # noqa: E402
import sim  # noqa: E402
from promdoc import (  # noqa: E402,F401  the conversion lives at the repository root, shared with connect.py
    MAX_GAP_SECONDS, MAX_EDGE_SECONDS, METRIC_LABEL, Points, _when, load_matrix, resample, _clamp, convert)

def _pairs(items: list[str]) -> dict[str, str]:
    pairs = [item.partition("=") for item in items]
    bad = [item for item, (old, sep, new) in zip(items, pairs) if not (old and sep and new)]
    if bad:
        raise ValueError(f"--map takes OLD=NEW, not {', '.join(bad)}")
    return {old: new for old, _, new in pairs}


def _load_inputs(inputs: list[str], service_label: str, rename: dict[str, str],
                 services: tuple[str, ...]) -> dict[tuple[str, str], Points]:
    series: dict[tuple[str, str], Points] = {}
    for item in inputs:
        metric, sep, path = item.partition("=")
        if not sep:
            metric, path = None, item
        elif metric not in sim.METRICS:
            raise ValueError(f"unknown metric {metric!r} in {item!r}; known: {', '.join(sim.METRICS)}")
        found = load_matrix(json.loads(Path(path).read_text()), metric, service_label, rename, services)
        twice = sorted(series.keys() & found.keys())
        if twice:
            raise ValueError(f"{path} repeats series already read: {', '.join(f'{s} {m}' for s, m in twice)}")
        series = {**series, **found}
    return series


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("inputs", nargs="+", metavar="[METRIC=]FILE", help="query_range answers, as JSON")
    parser.add_argument("--service-label", default="service", help="the label naming the service (default: service)")
    parser.add_argument("--map", action="append", default=[], metavar="OLD=NEW",
                        help="rename a service, e.g. onto the shop's names: cartservice=cart (repeatable)")
    parser.add_argument("--calls", type=Path, metavar="FILE",
                        help='your own call graph as JSON, {"service": ["services it calls"], ...}; '
                             "without it the services must be the shop's 11")
    parser.add_argument("--end", type=float, help="unix time of the last tick (default: the newest sample)")
    parser.add_argument("-o", "--output", type=Path, help="write here instead of to standard output")
    args = parser.parse_args(argv)
    try:
        calls = None if args.calls is None else byo.read_calls(json.loads(args.calls.read_text()))
        series = _load_inputs(args.inputs, args.service_label, _pairs(args.map), byo.services_of(calls))
        doc = convert(series, args.end, calls)
    except (OSError, ValueError, TypeError) as exc:  # pydantic's ValidationError is a ValueError
        sys.exit(f"prom_to_sherlog: {exc}")
    text = json.dumps(doc)
    if args.output is None:
        print(text)
    else:
        args.output.write_text(text)
        print(f"wrote {args.output}: {sim.WINDOW_TICKS} ticks of {sim.TICK_SECONDS} s", file=sys.stderr)


if __name__ == "__main__":
    main()
