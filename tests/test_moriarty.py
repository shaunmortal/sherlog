"""moriarty.py: the villain's plans, with a fake Claude client; fairness is code's, not the model's."""
import random
from types import SimpleNamespace as NS

import moriarty
from testbed.system import SERVICES, callers_of


def _client(chosen=None, fail=False):
    asked = []

    def create(**request):
        asked.append(request)
        if fail:
            raise OSError("model unreachable")
        return NS(content=[NS(type="tool_use", input=chosen)])
    return NS(messages=NS(create=create)), asked


def test_a_fair_plan_from_the_model_is_kept_and_it_sees_the_past_duels():
    chosen = {"service": "payments", "fault": "latency", "decoy": "catalog", "decoy_kind": "cpu", "taunt": "Catch me."}
    client, asked = _client(chosen)
    plan = moriarty.design(client, [{"service": "orders", "fault": "errors", "decoy": None, "sherlog_won": True}])
    assert plan == moriarty.Plan("payments", "latency", "catalog", "cpu", "Catch me.")
    assert asked[0]["tool_choice"] == {"type": "tool", "name": "design_outage"}
    assert "broke orders with errors" in asked[0]["messages"][0]["content"]


def test_a_decoy_the_fault_could_reach_is_unfair_and_replaced():
    caller = sorted(callers_of("payments"))[0]  # orders calls payments: its slowness would not be harmless
    plan = moriarty.Plan("payments", "latency", caller, "cpu", "")
    assert moriarty.unfair(plan) and moriarty.unfair(moriarty.Plan("payments", "latency", "payments", "cpu", ""))
    client, _ = _client({"service": "payments", "fault": "latency", "decoy": caller, "decoy_kind": "cpu", "taunt": ""})
    replaced = moriarty.design(client, [], random.Random(1))
    assert moriarty.unfair(replaced) is None


def test_a_failed_model_still_gives_a_fair_duel():
    client, _ = _client(fail=True)
    for seed in range(20):
        plan = moriarty.design(client, [], random.Random(seed))
        assert plan.service in SERVICES and moriarty.unfair(plan) is None
