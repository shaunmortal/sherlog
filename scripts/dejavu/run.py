"""Run the agent (the auto route, as POST /api/investigate runs it) on converted DejaVu documents, once per case.

    uv run --env-file .env --no-project --with-requirements requirements.txt \\
        python -I scripts/dejavu/run.py DOCS_DIR OUT.jsonl [--workers 4] [--budget-usd 5]

DOCS_DIR is one system's output of convert.py (documents plus answers.jsonl). The agent sees only the documents;
answers.jsonl is read after each run, for scoring. One line per case goes to OUT.jsonl as it finishes (ranked
suspects, answer or hand-over, citations, cost); a case already in OUT.jsonl is skipped, so a stopped run resumes.
Nothing here was tuned on these cases: same prompt, tools, verifier and 80% rule as the app.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import app  # noqa: E402
import bench  # noqa: E402
import byo  # noqa: E402
import investigate  # noqa: E402

_lock = threading.Lock()


def cost(verdict: dict) -> float:
    route = verdict.get("route") or [verdict.get("model")]
    usages = [verdict.get("first_usage"), verdict.get("usage")] if len(route) == 2 else [verdict.get("usage")]
    return round(sum(bench.cost_usd(u, m) for u, m in zip(usages, route) if u), 6)


def one(doc: Path) -> dict:
    inc = byo.to_incident(byo.IncidentDoc.model_validate_json(doc.read_text()))
    if inc.alarm is None:
        return {"case_id": doc.stem, "alarm": None, "answer": None, "ranks": [], "cost_usd": 0.0}
    events = list(investigate.incident_events(inc, client=app._live_client(), model=investigate.AUTO))
    verdict = next((e for e in events if e["type"] == "verdict"), {})
    causes = verdict.get("causes") or []
    return {"case_id": doc.stem, "alarm": inc.alarm, "answer": verdict.get("answer"),
            "escalation": verdict.get("escalation"), "route": verdict.get("route"),
            "ranks": [c["service"] for c in causes if c.get("verified")],
            "submitted": [c["service"] for c in causes], "confidence": causes[0]["confidence"] if causes else None,
            "errors": [e["message"] for e in events if e["type"] == "error"], "cost_usd": cost(verdict)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("docs", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--budget-usd", type=float, default=5.0)
    args = parser.parse_args()
    done = {json.loads(line)["case_id"] for line in args.out.read_text().splitlines()} if args.out.exists() else set()
    todo = sorted(p for p in args.docs.glob("*.json") if p.stem not in done)
    spent = [sum(json.loads(line)["cost_usd"] for line in args.out.read_text().splitlines())] if done else [0.0]
    print(f"{len(todo)} cases to run, {len(done)} done, ${spent[0]:.2f} spent", flush=True)

    def run(doc: Path) -> None:
        if spent[0] >= args.budget_usd:
            return
        record = one(doc)
        with _lock:
            spent[0] += record["cost_usd"]
            with args.out.open("a") as f:
                f.write(json.dumps(record) + "\n")
            print(f"{record['case_id']}: {record['answer'] or 'handed over'} (${spent[0]:.2f})", flush=True)

    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(run, todo))


if __name__ == "__main__":
    main()
