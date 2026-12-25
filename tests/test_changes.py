"""What changed? The recent deploys, each judged after the verdict from the evidence: roll it back, cleared, open for a
person, or out after the outage began. In hard mode the latest deploy is the decoy's, so blaming it would be wrong."""
import dataclasses
import hashlib
import json
import time

import pytest
from fastapi.testclient import TestClient

import app
import changes
import connect
import demoprom
import investigate
import sim
from tests.test_sources import jobs  # noqa: F401  live mode, shared state and jobs run at once

DEMO = "https://sherlog-jade.vercel.app" + demoprom.PATH
DEPLOYS_PER_OUTAGE = {False: (2, 3), True: (3, 4)}  # the broken service's, one or two harmless, and hard mode's decoy
HARD = [("db", "latency", 1234), ("cache", "memory", 42), ("currency", "latency", 314159)]
# sha256 of each outage's series, logs, onset and decoy, pinned on e0368e7, before the shop had deploys: they are drawn
# from a stream of their own, so no seed's telemetry or logs moved
PINNED = {
    ("payment", "errors", 7, False, None): "e3498bb227d8af3e",
    ("db", "latency", 1234, True, None): "6da9a2ea2559d7f9",
    ("cache", "memory", 42, True, None): "414accf5e068c384",
    ("checkout", "cpu", 99, False, None): "ae23ec6e15ae8f11",
    (None, None, 5, False, None): "f8e837740ab34ed6",
    ("currency", "latency", 314159, True, None): "0921ce3d920c7dab",
    ("db", "latency", 1234, True, "cache"): "e1d3045155b5812d",
}


def _top(service, verified=True):
    return {"service": service, "verified": verified}


def _row(rows, service):
    return next(r for r in rows if r["service"] == service)


@pytest.mark.parametrize("case", PINNED, ids=str)
def test_deploys_leave_every_seeds_telemetry_and_logs_byte_for_byte_as_they_were(case):
    root, fault, seed, hard, rolled_back = case
    inc = sim.simulate(root, fault, seed, hard, rolled_back=rolled_back)
    blob = json.dumps({"series": inc.series, "logs": [dataclasses.astuple(x) for x in inc.logs], "onset": inc.onset,
                       "decoy": inc.decoy}, sort_keys=True)
    assert hashlib.sha256(blob.encode()).hexdigest()[:16] == PINNED[case]


@pytest.mark.parametrize("hard", [False, True])
def test_the_broken_service_goes_out_shortly_before_its_fault_and_hard_modes_decoy_goes_out_last(hard):
    for seed in range(40):
        for root in sim.SERVICES:
            inc = sim.simulate(root, "errors", seed, hard)
            ticks = [d.tick for d in inc.deploys]
            mine = next(d for d in inc.deploys if d.service == root)
            assert ticks == sorted(ticks) and len({d.service for d in inc.deploys}) == len(inc.deploys)
            assert len(inc.deploys) in DEPLOYS_PER_OUTAGE[hard]
            assert inc.onset - sim.DEPLOY_LEAD_TICKS[1] <= mine.tick <= inc.onset - sim.DEPLOY_LEAD_TICKS[0]
            last = inc.deploys[-1]
            assert last.service == (inc.decoy if hard else root) and last.tick < inc.onset
            assert all(d.tick < mine.tick for d in inc.deploys if d.service not in (root, inc.decoy))


@pytest.mark.parametrize("root, fault, seed", HARD)
def test_when_the_latest_deploy_is_the_decoys_it_is_cleared_and_the_broken_services_is_rolled_back(root, fault, seed):
    inc = sim.simulate(root, fault, seed, hard=True)
    rows = changes.check(inc, inc.deploys, _top(root))
    latest = [r for r in rows if r["latest"]]
    assert latest == [rows[0]] and rows[0]["service"] == inc.decoy  # blaming the latest deploy blames the decoy
    assert rows[0]["status"] == "cleared" and rows[0]["reason"].startswith("only its ")
    assert "slowed none of its callers" in rows[0]["reason"]
    mine = _row(rows, root)
    assert mine["status"] == "rollback" and mine["reason"].endswith(f"the version before {mine['version']}")
    assert [r["tick"] for r in rows] == sorted((r["tick"] for r in rows), reverse=True)
    assert all(r["minutes_before_alarm"] == round((inc.alarm - r["tick"]) * sim.TICK_SECONDS / 60, 1) for r in rows)


def test_a_deploy_after_the_outage_began_cannot_have_started_it_even_the_suspects():
    inc = sim.simulate("payment", "errors", 7)
    late = sim.Deploy("payment", "v9.9.9", changes.began(inc) + changes.SLACK_TICKS + 1)
    rows = changes.check(inc, (*inc.deploys, late), _top("payment"))
    assert rows[0] == {**rows[0], "version": "v9.9.9", "latest": True, "status": "after", "reason": changes.AFTER}
    # the deploy before it is still the one to roll back, to the version before it
    assert [r["status"] for r in rows if r["service"] == "payment"] == ["after", "rollback"]
    # within a minute of the first abnormal reading it may still be the cause: readings are filled between scrapes
    close = dataclasses.replace(late, tick=late.tick - 1)
    assert _row(changes.check(inc, (close,), _top("payment")), "payment")["status"] == "rollback"


def test_only_a_suspect_whose_citations_passed_is_rolled_back_and_to_the_version_before_it():
    inc = sim.simulate("payment", "errors", 7)
    unchecked = _row(changes.check(inc, inc.deploys, _top("payment", verified=False)), "payment")
    assert unchecked["status"] == "open" and unchecked["reason"] == "its error rate is abnormal; a person should look"
    older = sim.Deploy("payment", "v1.0.0", -400)
    rows = [r for r in changes.check(inc, (*inc.deploys, older), _top("payment")) if r["service"] == "payment"]
    assert [r["status"] for r in rows] == ["rollback", "open"]
    assert rows[0]["reason"].endswith("roll this back to v1.0.0")
    assert "roll back the newer one first" in rows[1]["reason"]


def test_a_service_that_is_slow_or_failing_itself_stays_open_and_says_whether_the_suspect_explains_it():
    inc = sim.simulate("payment", "errors", 7)  # checkout calls payment, so it fails too
    checkout = sim.Deploy("checkout", "v3.0.0", 10)
    said = lambda top: _row(changes.check(inc, (checkout,), top), "checkout")  # noqa: E731
    look = "; a person should look"
    assert said(_top("payment"))["status"] == said(_top("db"))["status"] == said(None)["status"] == "open"
    assert said(_top("payment"))["reason"] == f"its error rate is abnormal, which can come from payment: it calls it{look}"
    assert said(_top("db"))["reason"] == f"its error rate is abnormal, which db cannot explain: it does not call it{look}"
    assert said(None)["reason"] == f"its error rate is abnormal{look}"
    slow = sim.simulate("db", "latency", 1234)  # frontend calls catalog, which calls db
    frontend = _row(changes.check(slow, (sim.Deploy("frontend", "v2.0.0", 10),), _top("db")), "frontend")
    assert frontend["reason"] == f"its latency is abnormal, which can come from db: it calls it through catalog{look}"


def test_a_service_that_stayed_normal_is_cleared():
    inc = sim.simulate("payment", "errors", 7)
    rows = changes.check(inc, (sim.Deploy("catalog", "v4.2.0", -353),), _top("payment"))
    assert rows == [{"service": "catalog", "version": "v4.2.0", "tick": -353, "minutes_before_alarm": 36.2,
                     "latest": True, "status": "cleared", "reason": "it stayed normal through the outage"}]


def test_only_cpu_or_memory_moving_clears_a_service_only_if_it_reports_its_latency_or_errors():
    root, fault, seed = HARD[0]
    inc = sim.simulate(root, fault, seed, hard=True)
    decoy = next(d for d in inc.deploys if d.service == inc.decoy)
    assert _row(changes.check(inc, (decoy,), _top(root)), inc.decoy)["status"] == "cleared"
    # the same service, reporting no latency or error rate: nothing shows whether its callers felt it
    own = {m: v for m, v in inc.series[inc.decoy].items() if m not in investigate.PROPAGATING}
    blind = {**inc.series, inc.decoy: own}
    row = _row(changes.check(dataclasses.replace(inc, series=blind), (decoy,), _top(root)), inc.decoy)
    assert row["status"] == "open" and "reports no latency or error rate" in row["reason"]


def test_no_deploys_or_no_alarm_means_nothing_to_judge_and_no_event():
    inc = sim.simulate("payment", "errors", 7)
    assert changes.check(inc, (), _top("payment")) == []
    quiet = sim.simulate(None, None, 5)
    assert quiet.alarm is None and quiet.deploys and changes.check(quiet, quiet.deploys, None) == []
    verdict = {"type": "verdict", "answer": None, "causes": [], "escalation": "no suspects submitted"}
    for incident in (dataclasses.replace(inc, deploys=()), quiet):
        assert "changes" not in [e["type"] for e in app._enrich(iter([verdict]), incident)]


def test_the_event_follows_the_verdict_and_a_failing_check_never_breaks_the_stream(monkeypatch):
    inc = sim.simulate("payment", "errors", 7)
    verdict = {"type": "verdict", "answer": "payment", "causes": [{**_top("payment"), "evidence": ["c0"]}]}
    events = list(app._enrich(iter([verdict, {"type": "truth"}]), inc))
    assert [e["type"] for e in events] == ["verdict", "impact", "changes", "truth"]  # who feels it: test_impact.py
    assert events[2] == {"type": "changes", "alarm": inc.alarm, "began": changes.began(inc),
                         "deploys": changes.check(inc, inc.deploys, verdict["causes"][0])}
    monkeypatch.setattr(changes, "check", lambda *_: 1 / 0)
    assert [e["type"] for e in app._enrich(iter([verdict, {"type": "truth"}]), inc)] == ["verdict", "impact", "truth"]


def test_a_hard_replay_shows_what_changed_between_its_verdict_and_its_truth():
    number = next(n for n, r in enumerate(app._replays(), 1) if r["record"].get("hard"))
    events = app.replay(number)
    kinds = [e["type"] for e in events]
    assert kinds[kinds.index("verdict") + 1:-1] == ["impact", "changes"] and kinds[-1] == "truth"
    record = app._replays()[number - 1]["record"]
    latest = events[kinds.index("changes")]["deploys"][0]
    assert latest["latest"] and latest["service"] == record["truth"]["decoy"]


# --- a team's store: kube-state-metrics' ReplicaSets ----------------------------------------------------------------

def test_the_demo_stores_replicasets_become_the_deploy_of_the_hours_broken_service():
    at = 1_765_000_000.0
    source = connect.Source(url=DEMO, queries=demoprom.QUERIES, simulated=True)
    deploys = connect.read_deploys(source, at, lambda url: demoprom.fetch(url, at), sim.SERVICES)
    root, fault, seed = demoprom.scenario(at)
    onset = sim.simulate(root, fault, seed).onset
    # the one made shortly before the fault; every service's ReplicaSet from days ago is no recent deploy
    assert [(d.service, d.tick) for d in deploys] == [(root, onset - demoprom.DEPLOY_LEAD_SECONDS // sim.TICK_SECONDS)]
    assert deploys[0].version.startswith(f"{root}-")


@pytest.mark.parametrize("answer", [
    {"status": "success", "data": {"resultType": "vector", "result": []}},       # no kube-state-metrics
    {"status": "error"}, {"data": {"result": 5}}, "not json",                    # an answer that is not one
    {"data": {"result": [{"metric": {"replicaset": "payment-7c9f"}, "value": [0, "nan"]},
                         {"metric": {"replicaset": "Payment-<b>"}, "value": [0, "1765000000"]},
                         {"metric": {"replicaset": "billing-7c9f"}, "value": [0, "1765000000"]},
                         {"metric": {}, "value": [0, "1765000000"]}, ["not", "a", "series"]]}},
])
def test_a_store_that_cannot_say_what_changed_gives_no_deploys_and_never_raises(answer):
    source = connect.Source(url="https://prom.example.com", queries={})
    assert connect.read_deploys(source, 1_765_000_000.0, lambda url: answer, sim.SERVICES) == ()

    def unreachable(url):
        raise OSError("connection refused")

    assert connect.read_deploys(source, 1_765_000_000.0, unreachable, sim.SERVICES) == ()


def test_a_job_from_the_demo_store_says_what_changed_after_its_verdict(jobs, monkeypatch):
    end = time.time()
    root = demoprom.truth(end)["root"]

    def names_the_root(inc, **_):
        yield investigate.telemetry_event(inc)
        yield {"type": "verdict", "answer": root, "causes": [{**_top(root), "evidence": ["c0"]}], "escalation": None}

    monkeypatch.setattr(investigate, "incident_events", names_the_root)
    api = TestClient(app.app)
    started = api.post("/api/jobs/investigate-source", json={"source": {"url": DEMO}, "end": end})
    assert started.status_code == 202, started.text
    assert set(started.json()) == {"job", "demo", "end"}  # the answer itself is as it was
    events = api.get("/api/jobs/events", params={"job": started.json()["job"], "start": 0}).json()["events"]
    assert [e["type"] for e in events][-4:] == ["verdict", "impact", "changes", "agent_end"]
    assert [(d["service"], d["status"]) for d in events[-2]["deploys"]] == [(root, "rollback")]
