"""The general-purpose agent baseline (scripts/benchmark/general_agent.py): it sees no more than Sherlog's agent, and
its ranking is read from its reply strictly."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts" / "benchmark")]

import general_agent as ga  # noqa: E402


def test_the_document_is_cut_to_the_ticks_sherlogs_agent_sees():
    doc = {"series": {"a": {"cpu": list(range(120))}}, "calls": {"a": []},
           "logs": [{"tick": 10, "service": "a", "level": "WARN", "text": "x"},
                    {"tick": 70, "service": "a", "level": "ERROR", "text": "y"}]}
    seen = ga.visible(doc, now=66)
    assert seen["series"]["a"]["cpu"] == list(range(67))
    assert [line["tick"] for line in seen["logs"]] == [10]
    assert doc["series"]["a"]["cpu"] == list(range(120))  # the original is not changed


def test_the_ranking_is_the_last_one_given_kept_to_known_services():
    text = 'first {"ranking": ["x"]} then\n{"ranking": ["Cart", "nope", "cart", "db", "a", "b", "c", "d"]}'
    assert ga.parse_ranking(text, ["cart", "db", "a", "b", "c", "d"]) == ["cart", "db", "a", "b", "c"]


def test_a_reply_without_a_ranking_ranks_nothing():
    assert ga.parse_ranking("I think it is cart.", ["cart"]) == []
    assert ga.parse_ranking('{"ranking": [}', ["cart"]) == []
