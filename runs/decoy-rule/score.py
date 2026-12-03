"""Score decoy-mode runs: python3 -I runs/decoy-rule/score.py runs/decoy-rule/*.jsonl"""
import json
import sys


def top_suspect(record: dict) -> str | None:
    verdicts = [e for e in record["events"] if e.get("type") == "verdict"]
    causes = verdicts[-1].get("causes") if verdicts else None
    return causes[0].get("service") if causes else None


for path in sys.argv[1:]:
    rows = [json.loads(line) for line in open(path) if line.strip()]
    truths = [r["truth"] for r in rows]
    answered = [t for t in truths if t["answered"]]
    right = sum(t["ai_answer"] == t["root"] for t in answered)
    print(f"{path.split('/')[-1]}: n={len(rows)} first suspect right={sum(t['ai_top1'] for t in truths)} "
          f"answered={len(answered)} (right {right}, wrong {len(answered) - right}) "
          f"decoy as first suspect={sum(top_suspect(r) == r['truth'].get('decoy') for r in rows)} "
          f"failed runs={sum(bool(r.get('errors')) for r in rows)}")
