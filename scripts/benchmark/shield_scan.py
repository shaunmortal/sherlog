"""How often shield.py would remove an ordinary log line: every real line of the benchmark suites, through shield.

    ~/sherlog-bench/bench-env/bin/python -I scripts/benchmark/shield_scan.py TASKS_DIR [DOCS_DIR ...]

TASKS_DIR holds the RCAEval cases as fetch.py lays them out (<suite>/cases/<case>/logs.parquet: every line each
container wrote, at every level). Each DOCS_DIR holds Sherlog documents (<case>.json), whose log lines are read too
(the OTel suites' documents carry the lines their converters kept). The benchmark's lines were written by the
systems under test, never by an attacker, so every line removed is a false alarm.

Writes runs/real-benchmark/shield-scan.json: lines and distinct lines per source, how many were removed, and the
removed lines themselves (at most 50, cut to 240 characters).
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import shield  # noqa: E402

OUT = ROOT / "runs" / "real-benchmark" / "shield-scan.json"
KEPT = 50
CACHED = 100_000  # lines remembered per worker: the same lines recur from file to file


@lru_cache(maxsize=CACHED)
def removed(text: str) -> bool:
    return shield.reason(shield.plain(text)) is not None


def scan_parquet(path: Path) -> tuple[int, int, Counter]:
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    column = pq.read_table(path, columns=["message"]).column("message")
    counts = pc.value_counts(column).to_pylist()
    flagged = Counter({row["values"]: row["counts"] for row in counts
                       if row["values"] is not None and removed(row["values"])})
    return len(column), len(counts), flagged


def scan_doc(path: Path) -> tuple[int, int, Counter]:
    texts = Counter(e["text"] for e in json.loads(path.read_text()).get("logs") or [])
    return sum(texts.values()), len(texts), Counter({t: n for t, n in texts.items() if removed(t)})


def tally(name: str, scan, paths: list[Path], flagged_all: list) -> dict:
    lines = unique = removed = 0
    with ProcessPoolExecutor() as pool:
        for n, u, flagged in pool.map(scan, paths, chunksize=4):
            lines, unique, removed = lines + n, unique + u, removed + sum(flagged.values())
            flagged_all.extend({"source": name, "count": c, "text": t[:240]} for t, c in flagged.items())
    print(f"{name:24} {len(paths):5} files {lines:12,} lines {unique:11,} distinct  removed {removed}")
    return {"files": len(paths), "lines": lines, "distinct": unique, "removed": removed}


def main() -> None:
    tasks, docs = Path(sys.argv[1]), [Path(p) for p in sys.argv[2:]]
    sources, flagged = {}, []
    for suite in sorted(p for p in tasks.iterdir() if (p / "cases").is_dir()):
        sources[suite.name] = tally(suite.name, scan_parquet, sorted(suite.glob("cases/*/logs.parquet")), flagged)
    for folder in docs:
        sources[folder.name] = tally(folder.name, scan_doc, sorted(folder.glob("*.json")), flagged)
    total = {k: sum(s[k] for s in sources.values()) for k in ("files", "lines", "distinct", "removed")}
    print(f"{'all':24} {total['files']:5} files {total['lines']:12,} lines {total['distinct']:11,} distinct  "
          f"removed {total['removed']}")
    flagged.sort(key=lambda f: -f["count"])
    OUT.write_text(json.dumps({"sources": sources, "total": total, "removed_lines": flagged[:KEPT]}, indent=1) + "\n")
    print(f"-> {OUT}")


if __name__ == "__main__":
    main()
