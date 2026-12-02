"""Score the DejaVu runs: one record per case (the true cause, the auto route's ranking and answer, the no-AI
rankings), then the summary the README quotes. `cases` needs the converted documents (convert.py); `summary` needs
only the committed records, so anyone can recompute the numbers with no data download and no API key.

    python -I scripts/dejavu/score.py cases DOCS_DIR RUNS.jsonl runs/dejavu/A1.jsonl
    python -I scripts/dejavu/score.py summary runs/dejavu        # writes runs/dejavu/results.json

Data: DejaVu (Li et al., FSE 2022), zenodo.org/records/6955909, CC BY 4.0: telemetry from an ISP's and a bank's
production systems, with faults their engineers injected.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import bench  # noqa: E402
import byo  # noqa: E402
import investigate  # noqa: E402
import sim  # noqa: E402

SYSTEMS = {
    "A1": "an ISP's production system: 17 components, 78 injected faults",
    "B": "a bank's production system: 29 components, 158 injected faults",
}
# AC@1 the DejaVu paper reports for methods trained on labelled past faults. Its system A is A1 and A2 together,
# so A1 alone is not directly comparable.
PAPER = {
    "A1": {"system": "A (A1 and A2 together)", "dejavu": 0.77, "random_forest": 0.73},
    "B": {"system": "B", "dejavu": 0.66, "random_forest": 0.84},
}
RULES = ("zscore", "graph")
TOP = 3


def cases(docs: Path, runs: Path) -> list[dict]:
    """One record per run: what the agent ranked and answered, beside the truth and the no-AI rankings."""
    truth = {a["case_id"]: a["service"] for a in map(json.loads, (docs / "answers.jsonl").read_text().splitlines())}
    out = []
    for run in map(json.loads, runs.read_text().splitlines()):
        inc = byo.to_incident(byo.IncidentDoc.model_validate_json((docs / f"{run['case_id']}.json").read_text()))
        out.append({"case_id": run["case_id"], "truth": truth[run["case_id"]], "answer": run["answer"],
                    "escalation": run.get("escalation"), "ranks": run["ranks"][:TOP], "cost_usd": run["cost_usd"],
                    "zscore": sim.zscore_ranking(inc)[:TOP], "graph": investigate.graph_ranking(inc)[:TOP]})
    return sorted(out, key=lambda r: r["case_id"])


def _first(rows: list[dict], key: str) -> list[bool]:
    return [r[key][:1] == [r["truth"]] for r in rows]


def summary(rows: list[dict]) -> dict:
    """AC@1 and AC@3 of the agent's ranking, how often its committed answers were right, and the paired test
    against each no-AI rule on the same cases."""
    n, agent = len(rows), _first(rows, "ranks")
    answered = [r for r in rows if r["answer"]]
    rules = {}
    for rule in RULES:
        hits = _first(rows, rule)
        rules[rule] = {"ac1": round(sum(hits) / n, 3),
                       "only_agent_right": sum(a and not b for a, b in zip(agent, hits)),
                       "only_rule_right": sum(b and not a for a, b in zip(agent, hits)),
                       "mcnemar_p": float(f"{bench.mcnemar_p(agent, hits):.2g}")}
    return {"n": n,
            "agent": {"ac1": round(sum(agent) / n, 3),
                      "ac3": round(sum(r["truth"] in r["ranks"] for r in rows) / n, 3),
                      "answered": len(answered),
                      "right_when_answered": sum(r["answer"] == r["truth"] for r in answered),
                      "handed_over": n - len(answered),
                      "cost_usd": round(sum(r["cost_usd"] for r in rows), 2)},
            "no_ai": rules}


def results(folder: Path) -> dict:
    out = {}
    for system, about in SYSTEMS.items():
        rows = [json.loads(line) for line in (folder / f"{system}.jsonl").read_text().splitlines()]
        out[system] = {"data": about, **summary(rows), "paper": PAPER[system]}
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="step", required=True)
    one = sub.add_parser("cases")
    one.add_argument("docs", type=Path)
    one.add_argument("runs", type=Path)
    one.add_argument("out", type=Path)
    sub.add_parser("summary").add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.step == "cases":
        args.out.write_text("".join(json.dumps(r) + "\n" for r in cases(args.docs, args.runs)))
        return
    scored = results(args.folder)
    (args.folder / "results.json").write_text(json.dumps(scored, indent=2) + "\n")
    print(json.dumps(scored, indent=2))


if __name__ == "__main__":
    main()
