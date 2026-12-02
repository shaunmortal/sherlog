"""scripts/dejavu/score.py: the summary math, and the committed results are what the committed records give."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("dejavu_score", ROOT / "scripts/dejavu/score.py")
score = importlib.util.module_from_spec(spec)
spec.loader.exec_module(score)


def _row(truth, ranks, answer, rule):
    return {"truth": truth, "ranks": ranks, "answer": answer, "cost_usd": 0.01, "zscore": rule, "graph": rule}


def test_the_summary_separates_ranking_answers_and_hand_overs():
    rows = [_row("a", ["a", "b"], "a", ["b"]),      # right, answered
            _row("a", ["a"], None, ["a"]),          # right first suspect, handed over
            _row("c", ["b", "c"], "b", ["c"])]      # wrong answer; right in the top 3
    got = score.summary(rows)
    assert got["agent"] == {"ac1": 0.667, "ac3": 1.0, "answered": 2, "right_when_answered": 1, "handed_over": 1,
                            "cost_usd": 0.03}
    assert got["no_ai"]["graph"]["ac1"] == 0.667
    assert got["no_ai"]["graph"]["only_agent_right"] == 1 and got["no_ai"]["graph"]["only_rule_right"] == 1


def test_the_committed_results_are_recomputed_from_the_committed_records():
    folder = ROOT / "runs/dejavu"
    assert json.loads((folder / "results.json").read_text()) == score.results(folder)
