"""Run published statistical baselines (RCAEval's BARO and n-sigma) on the very documents Sherlog reads, so a suite
whose published numbers came from other inputs (OPS-Lite, the RCABench FSE'26 benchmark) still gets a like-for-like
comparison. Each method sees every tick of the document, 5 minutes before the stated fault time and 5 after: more
than Sherlog sees. A metric column's service is the document's own. No API calls. Run in the benchmark environment.

    python -I scripts/benchmark/doc_baselines.py DOCS_DIR ops|fse|re2|re3 [--set test]

Records go to <runs>/<set>/<method>-doc.jsonl, which study.py scores with the rest.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd
from RCAEval.e2e import nsigma
from RCAEval.e2e.baro import baro

sys.path.insert(0, str(Path(__file__).resolve().parent))
import study  # noqa: E402  (it puts the repository on sys.path)
import sim  # noqa: E402

METHODS = {"baro": baro, "nsigma": nsigma}


def frame(doc: dict) -> tuple[pd.DataFrame, dict[str, str]]:
    """The document as RCAEval's table: a time column and one column per (service, metric)."""
    columns = {f"{s}_{m}": values for s, by_metric in doc["series"].items() for m, values in by_metric.items()}
    owner = {f"{s}_{m}": s for s, by_metric in doc["series"].items() for m in by_metric}
    ticks = {len(v) for v in columns.values()}
    if len(ticks) != 1:
        raise ValueError(f"series of different lengths: {sorted(ticks)}")
    times = [t * doc["tick_seconds"] for t in range(ticks.pop())]
    return pd.DataFrame({"time": times, **columns}), owner


def ranking(method: str, doc: dict) -> list[str]:
    table, owner = frame(doc)
    inject = sim.BASELINE_TICKS * doc["tick_seconds"]  # the stated fault time, as Sherlog is told it
    ranked = METHODS[method](table, inject_time=inject, dataset="sherlog-doc")["ranks"]
    return list(dict.fromkeys(owner[c] for c in ranked))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("docs", type=Path)
    parser.add_argument("suite", choices=tuple(study.RUNS))
    parser.add_argument("--set", default="test", choices=("dev", "test"))
    args = parser.parse_args()
    runs = study.RUNS[args.suite]
    cases = json.loads((runs / "split.json").read_text())[args.set]
    for method in METHODS:
        out = runs / args.set / f"{method}-doc.jsonl"
        with out.open("w") as f:
            for case_id in cases:
                doc = json.loads((args.docs / f"{case_id}.json").read_text())
                f.write(json.dumps({"case_id": case_id, "method": f"{method}-doc", "ranks": ranking(method, doc)}) + "\n")
        print(f"{len(cases)} cases -> {out}", flush=True)


if __name__ == "__main__":
    main()
