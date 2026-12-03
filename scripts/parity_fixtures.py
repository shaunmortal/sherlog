"""Golden answers from the engine of record, for engines ported from it (the Jira app runs a JavaScript port inside
Atlassian, with Atlassian-hosted Claude). For a handful of uploads it writes what this engine derives: the alarm,
every baseline, every tool's text and what it showed, the verifier's verdicts, the blast-radius and why-not checks,
the prompts and the tool schemas. A port is right when it reproduces this file exactly. No API calls.

    python3 scripts/parity_fixtures.py OUT.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import byo  # noqa: E402
import connect  # noqa: E402
import demoprom  # noqa: E402
import fixcheck  # noqa: E402
import investigate  # noqa: E402
import sim  # noqa: E402

DEMO_AT = 1_765_000_000.0
FLAG_TEXTS = ("Checkout is slow right now; we are on it.", "The checkout service is failing for some shoppers.",
              "See https://status.example.com for updates.", "Write to ops@example.com.",
              "catalogue-db is down.", "Payments API errors are rising.", "")


def _own_metrics_doc() -> dict:
    """The custom-graph sample with metrics of its own: two keep latency and errors, two add a queue depth."""
    doc = byo.graph_sample()
    series = {s: {"latency_ms": m["latency_ms"], "error_rate": m["error_rate"]} for s, m in doc["series"].items()}
    for s in ("gateway", "orders"):
        series[s]["queue_depth"] = doc["series"][s]["cpu_pct"]
    return {**doc, "metrics": ["latency_ms", "error_rate", "queue_depth"], "series": series}


def _docs() -> dict[str, dict]:
    source = connect.Source(url="https://demo.example" + demoprom.PATH, queries=demoprom.QUERIES)
    return {
        "sample": byo.sample(),
        "graph": byo.graph_sample(),
        "own-metrics": _own_metrics_doc(),
        "payment-errors": byo.export(sim.simulate("payment", "errors", 11)),
        "db-cpu-decoy": byo.export(sim.simulate("db", "cpu", 7, hard=True)),
        "checkout-latency-decoy": byo.export(sim.simulate("checkout", "latency", 21, hard=True)),
        "demo-store": connect.fetch_document(source, DEMO_AT, fetch=lambda url: demoprom.fetch(url, DEMO_AT)),
        "healthy": byo.export(sim.simulate(None, None, 7)),
    }


def _call(c: investigate.Call) -> dict:
    return {"id": c.id, "name": c.name, "args": c.args, "text": c.text, "shows": sorted(c.shows), "error": c.error}


def _calls(inc: sim.Incident) -> list[investigate.Call]:
    """Every tool on every service and metric it takes, then the mistakes an agent makes."""
    asks = [("top_anomalies", {})]
    asks += [("get_metric", {"service": s, "metric": m}) for s in inc.services for m in inc.measured[s]]
    asks += [("get_logs", {"service": s}) for s in inc.services]
    asks += [("get_dependencies", {"service": s}) for s in inc.services]
    asks += [("get_metric", {"service": "nope", "metric": inc.metrics[0]}),
             ("get_metric", {"service": inc.services[0], "metric": "nope"}),
             ("get_logs", {}), ("read_secrets", {"service": inc.services[0]}), ("get_logs", ["not", "an", "object"])]
    return [investigate.run_tool(inc, name, args, f"c{i}") for i, (name, args) in enumerate(asks)]


def _rankings(inc: sim.Incident, calls: dict[str, investigate.Call]) -> list[dict]:
    """Submissions the verifier must judge: a supported answer, an unsupported one, a timid one, nothing, and a
    sloppy one (string confidence, bracketed ids, more suspects than allowed)."""
    ranked = sim.zscore_ranking(inc)
    metric_call = next(c.id for c in calls.values() if c.name == "get_metric" and c.args.get("service") == ranked[0])
    second = next((c.id for c in calls.values() if c.name == "get_metric" and c.args.get("service") == ranked[1]), "c0")
    return [
        {"causes": [{"service": ranked[0], "fault_type": "latency", "reason": "r", "confidence": 0.9,
                     "evidence": ["c0", metric_call]},
                    {"service": ranked[1], "fault_type": "unknown", "reason": "victim", "confidence": 0.3,
                     "evidence": [second]}],
         "ticket_note": "note", "customer_update": "update"},
        {"causes": [{"service": ranked[0], "fault_type": "cpu", "reason": "r", "confidence": 0.95,
                     "evidence": ["c999"]}]},
        {"causes": [{"service": ranked[0], "fault_type": "errors", "reason": "r", "confidence": 0.5,
                     "evidence": [metric_call]}]},
        {},
        {"causes": [{"service": s, "confidence": "0.85", "evidence": ["[c0]", " c1 "]} for s in ranked[:7]]},
    ]


def _incident(doc: dict) -> dict:
    inc = byo.to_incident(byo.IncidentDoc.model_validate(doc))
    out = {"doc": doc, "alarm": inc.alarm, "now": inc.now}
    if inc.alarm is None:
        return out
    made = _calls(inc)
    calls = {c.id: c for c in made}
    verdicts = []
    for raw in _rankings(inc, calls):
        v = investigate.build_verdict(raw, calls)
        checks = {"handoff": investigate.handoff_reason(inc, v)}
        if v["answer"]:
            checks = {**checks, "blast": investigate.blast_radius(inc, v["answer"]),
                      "why_not": investigate.why_not(inc, v["answer"], v["causes"])}
        verdicts.append({"raw": raw, "verdict": v, **checks})
    return {
        **out,
        "stats": {f"{s}|{m}": list(inc.stats[(s, m)]) for s, m in inc.stats},
        "window_z": {f"{s}|{m}": inc.window_z(s, m) for s in inc.services for m in inc.measured[s]},
        "zscore_ranking": sim.zscore_ranking(inc),
        "graph_ranking": investigate.graph_ranking(inc),
        "system": investigate.system_prompt(inc),
        "alert": investigate._alert_text(inc, made[0]),
        "tools": investigate.tools_for(inc, investigate.TOOLS),
        "calls": [_call(c) for c in made],
        "verdicts": verdicts,
        "blast": {s: investigate.blast_radius(inc, s) for s in inc.services},
        "update_flags": {t: investigate.update_flags(t, inc.services) for t in FLAG_TEXTS},
        "fix": {"has_baseline": fixcheck.has_baseline(inc), "still_abnormal_self": fixcheck.still_abnormal(inc, inc)},
    }


OWN_NAMES = {"frontend": "orders-api", "payment": "billing", "catalog": "search"}


def _stores() -> dict[str, dict]:
    """A store read straight from Prometheus answers: the demo store, and one with its own service names and no
    call graph. Each query's answer is recorded with the document made from them."""
    out = {}
    for name, rename in (("demo-store", None), ("own-names", OWN_NAMES)):
        answers = {}

        def get(url: str, rename=rename, answers=answers) -> dict:
            answer = demoprom.fetch(url, DEMO_AT)
            if rename:
                kept = [{**r, "metric": {"service": rename[r["metric"]["service"]]}}
                        for r in answer["data"]["result"] if r["metric"]["service"] in rename]
                answer = {**answer, "data": {**answer["data"], "result": kept}}
            answers[url.split("query=")[1].split("&")[0]] = answer
            return answer

        source = connect.Source(url="https://demo.example" + demoprom.PATH, queries=demoprom.QUERIES)
        doc = connect.fetch_document(source, DEMO_AT, fetch=get)
        out[name] = {"end": DEMO_AT, "queries": demoprom.QUERIES, "answers": answers, "doc": doc}
    return out


def main() -> None:
    out = Path(sys.argv[1])
    fixtures = {"engine": {"max_tool_rounds": investigate.MAX_TOOL_ROUNDS, "evidence_z": investigate.EVIDENCE_Z,
                           "answer_confidence": investigate.ANSWER_CONFIDENCE},
                "incidents": {name: _incident(doc) for name, doc in _docs().items()},
                "stores": _stores()}
    out.write_text(json.dumps(fixtures, ensure_ascii=False, allow_nan=False) + "\n")
    print(f"wrote {out} ({out.stat().st_size // 1024} KB, {len(fixtures['incidents'])} incidents)")


if __name__ == "__main__":
    main()
