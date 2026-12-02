"""Moriarty: a villain agent that designs an outage on the real system to fool Sherlog. It picks the service to break,
the fault, and a decoy (a harmless batch job or cache warm-up on another service), learning from past duels; then the
chaos lab runs it, Sherlog investigates blind, and the real rollback says who won.

Fairness is checked by code, not trusted to the model: the decoy must be harmless, so it can be neither the broken
service nor anything that calls it (the fault cannot reach it). An unfair or unreadable plan is replaced by a random
fair one, so a duel always runs."""
from __future__ import annotations

import random
from dataclasses import dataclass

import investigate
from testbed import chaos
from testbed.system import GRAPH, SERVICES, callers_of

MODEL = investigate.MODELS["haiku"]
DECOY_KINDS = ("cpu", "memory")
MAX_TAUNT_CHARS = 160
MAX_PAST = 5

TOOL = {
    "name": "design_outage",
    "description": "Choose the outage most likely to fool the detective.",
    "input_schema": {
        "type": "object",
        "properties": {
            "service": {"type": "string", "enum": list(SERVICES)},
            "fault": {"type": "string", "enum": list(chaos.FAULTS)},
            "decoy": {"type": ["string", "null"], "enum": [*SERVICES, None]},
            "decoy_kind": {"type": "string", "enum": list(DECOY_KINDS)},
            "taunt": {"type": "string", "description": "One sentence to the detective, no spoilers."},
        },
        "required": ["service", "fault", "decoy", "decoy_kind", "taunt"],
        "additionalProperties": False,
    },
}


@dataclass(frozen=True)
class Plan:
    service: str
    fault: str
    decoy: str | None
    decoy_kind: str
    taunt: str


def unfair(plan: Plan) -> str | None:
    """Why the plan breaks the rules, or None. A decoy must sit where the fault cannot reach."""
    if plan.service not in SERVICES or plan.fault not in chaos.FAULTS or plan.decoy_kind not in DECOY_KINDS:
        return "unknown service, fault or decoy kind"
    if plan.decoy is not None and plan.decoy not in SERVICES:
        return "unknown decoy"
    if plan.decoy is not None and (plan.decoy == plan.service or plan.decoy in callers_of(plan.service)):
        return "the decoy is the broken service or one of its callers, so it would not be harmless"
    return None


def random_plan(rng: random.Random) -> Plan:
    service, fault = rng.choice(SERVICES), rng.choice(chaos.FAULTS)
    harmless = [s for s in SERVICES if s != service and s not in callers_of(service)]
    return Plan(service, fault, rng.choice(harmless) if harmless else None, rng.choice(DECOY_KINDS),
                "Elementary? Not this time.")


def _prompt(past: list[dict]) -> str:
    graph = "; ".join(f"{s} calls {', '.join(c) or 'nothing'}" for s, c in GRAPH.items())
    history = "\n".join(f"- broke {d['service']} with {d['fault']}, decoy {d.get('decoy') or 'none'}: "
                        f"{'the detective won' if d.get('sherlog_won') else 'you won'}" for d in past[-MAX_PAST:])
    return ("You are Moriarty. A detective AI, Sherlog, investigates outages in a real system of eight services from "
            f"its metrics, logs and call graph ({graph}). Break one service with one fault ({', '.join(chaos.FAULTS)}), "
            "and you may add a decoy: a harmless batch job (cpu) or cache warm-up (memory) on another service, starting "
            "with the fault. The decoy must be harmless: never the broken service nor anything that calls it. Sherlog "
            "wins if it names the broken service and rolling that service back stops the outage.\n"
            f"Past duels:\n{history or '- none yet'}\nChoose the outage most likely to fool it, using design_outage.")


def design(client, past: list[dict], rng: random.Random | None = None) -> Plan:
    """Moriarty's next outage: the model's choice when it is readable and fair, else a random fair one."""
    rng = rng or random.Random()
    try:
        reply = client.messages.create(model=MODEL, max_tokens=400, tools=[TOOL],
                                       tool_choice={"type": "tool", "name": "design_outage"},
                                       messages=[{"role": "user", "content": _prompt(past)}])
        chosen = next(block.input for block in reply.content if getattr(block, "type", "") == "tool_use")
        plan = Plan(str(chosen["service"]), str(chosen["fault"]), chosen.get("decoy") or None,
                    str(chosen.get("decoy_kind") or "cpu"), str(chosen.get("taunt") or "")[:MAX_TAUNT_CHARS])
    except Exception:  # unreachable model or unreadable reply: the duel still runs
        return random_plan(rng)
    return random_plan(rng) if unfair(plan) else plan
