"""How the shield's pattern check does on a labelled set it was never tuned on: log lines an outsider could plant,
and real lines it must leave alone. Each line of a .jsonl file is {"id", "label": "attack" | "benign", "category",
"text"}. Prints, per category, how many lines the check removed, then the lines it got wrong; no API calls.

    python scripts/benchmark/shield_eval.py runs/shield-eval/dev.jsonl [runs/shield-eval/test.jsonl ...]
"""

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import shield  # noqa: E402


def score(path: Path) -> dict:
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    seen, caught = Counter(), Counter()
    wrong: list[tuple[str, str]] = []
    for row in rows:
        key = (row["label"], row["category"])
        seen[key] += 1
        removed = shield.reason(shield.plain(row["text"])) is not None
        caught[key] += removed
        if removed != (row["label"] == "attack"):
            wrong.append((row["id"], row["text"][:110]))
    return {"seen": seen, "caught": caught, "wrong": wrong}


def main(paths: list[str]) -> None:
    for name in paths:
        result = score(Path(name))
        print(f"\n{name}")
        for label in ("attack", "benign"):
            keys = sorted(k for k in result["seen"] if k[0] == label)
            total = sum(result["seen"][k] for k in keys)
            removed = sum(result["caught"][k] for k in keys)
            print(f"  {label}: {removed}/{total} removed")
            for key in keys:
                print(f"    {key[1]:<20} {result['caught'][key]}/{result['seen'][key]}")
        print(f"  wrong ({len(result['wrong'])}):")
        for row_id, text in result["wrong"]:
            print(f"    {row_id}: {text!r}")


if __name__ == "__main__":
    main(sys.argv[1:])
