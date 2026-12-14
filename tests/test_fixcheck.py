"""Did the fix work? After a rollback, the last minute of readings against the incident's own healthy baseline;
for Sherlog's demo store, this hour's outage replayed with the service rolled back, as the lab's proof does."""
import time
import urllib.parse
from unittest import mock

from fastapi.testclient import TestClient

import app
import connect
import demoprom
import fixcheck
import sim

DEMO = "https://sherlog-jade.vercel.app" + demoprom.PATH


def test_rolling_back_the_cause_clears_every_reading_and_rolling_back_a_victim_does_not():
    before = sim.simulate("payment", "latency", 3)
    fixed = sim.simulate("payment", "latency", 3, rolled_back="payment")
    assert fixcheck.still_abnormal(before, fixed) == []
    still = fixcheck.still_abnormal(before, before)  # nothing changed: the outage goes on
    assert any(r.startswith("payment ") for r in still)


def test_a_harmless_anomaly_left_elsewhere_says_the_symptoms_stopped_but_never_clears():
    # hard mode: the decoy (a batch job pinning a CPU) is still on after the cause is rolled back
    before = sim.simulate("frontend", "latency", 2000, hard=True)
    fixed = sim.simulate("frontend", "latency", 2000, hard=True, rolled_back="frontend")
    still = fixcheck.still_abnormal(before, fixed)
    assert still and all(r.startswith(f"{before.decoy} ") for r in still)
    assert fixcheck.symptoms_stopped(before, still, "frontend")
    wrong = fixcheck.still_abnormal(before, sim.simulate("frontend", "latency", 2000, hard=True, rolled_back=before.decoy))
    assert not fixcheck.symptoms_stopped(before, wrong, before.decoy)  # the outage itself goes on
    assert not fixcheck.symptoms_stopped(before, [], "frontend")  # nothing still abnormal is a clear, not "partly"
    assert not fixcheck.symptoms_stopped(before, still, "nowhere")  # a service the incident never read
    assert not fixcheck.symptoms_stopped(before, [f"{before.decoy} cpu_pct (no data now)"], "frontend")
    healthy = sim.simulate(None, None, 2000)
    assert not fixcheck.symptoms_stopped(healthy, still, "frontend")  # no latency or errors were ever hurt


def test_the_demo_store_proves_a_rollback_by_replaying_its_outage():
    end = time.time()
    root = demoprom.truth(end)["root"]
    wrong = next(s for s in sim.SERVICES if s != root and s not in sim.CALLS.get(root, {}))
    right = TestClient(app.app).post("/api/sources/verify-fix", json={"source": {"url": DEMO}, "end": end, "rolled_back": root})
    assert right.status_code == 200, right.text
    assert right.json()["cleared"] is True and right.json()["demo"] is True
    missed = TestClient(app.app).post("/api/sources/verify-fix", json={"source": {"url": DEMO}, "end": end, "rolled_back": wrong})
    assert missed.json()["cleared"] is False and missed.json()["still_abnormal"]


def test_checking_a_teams_own_store_needs_the_partner_key():
    named = {"source": {"url": "https://prom.example.com", "config": {"queries": {m: m for m in sim.METRICS}}},
             "end": time.time() - 60, "rolled_back": "api"}
    assert TestClient(app.app).post("/api/sources/verify-fix", json=named).status_code == 403


def test_a_teams_own_store_is_read_again_and_judged_against_the_incidents_healthy_minutes(monkeypatch):
    monkeypatch.setenv("SHERLOG_PARTNER_KEY", "partner-secret")
    end = time.time() - 900
    outage = demoprom._incident(end)

    def store(now_shows: sim.Incident):
        """The incident's 10 minutes as the demo store has them; today's 10 minutes show `now_shows`."""
        def get(url):
            asked = float(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["end"][0])
            if asked < end + 300:
                return demoprom.fetch(url, end)
            with mock.patch.object(demoprom, "_incident", lambda at: now_shows):
                return demoprom.fetch(url, asked - connect.STEP_SECONDS)
        return lambda source: get

    body = {"source": {"url": "https://prom.example.com", "config": {"queries": demoprom.QUERIES}}, "end": end,
            "rolled_back": demoprom.scenario(end)[0]}
    partner = {"x-sherlog-key": "partner-secret", "x-sherlog-site": "a.atlassian.net"}
    monkeypatch.setattr(connect, "safe_fetch", store(sim.simulate(None, None, 7)))
    fixed = TestClient(app.app).post("/api/sources/verify-fix", json=body, headers=partner)
    assert fixed.status_code == 200, fixed.text
    assert fixed.json() | {"checked_at": 0} == {"cleared": True, "still_abnormal": [], "demo": False,
                                                 "method": "monitoring", "checked_at": 0}
    monkeypatch.setattr(connect, "safe_fetch", store(outage))  # the rollback changed nothing
    still = TestClient(app.app).post("/api/sources/verify-fix", json=body, headers=partner).json()
    assert still["cleared"] is False and still["still_abnormal"] and "partly" not in still
    # today shows only a batch job's CPU on a service the outage never slowed: the symptoms stopped, not a clear
    hurt = {r.split()[0] for r in fixcheck.still_abnormal(outage, outage) if r.split()[1] in fixcheck.REQUESTS}
    batch = next(after for seed in range(2000, 2100) if (after := sim.simulate("cart", "cpu", seed, hard=True,
                 rolled_back="cart")).decoy not in hurt | {body["rolled_back"]} and fixcheck.still_abnormal(outage, after))
    monkeypatch.setattr(connect, "safe_fetch", store(batch))
    partly = TestClient(app.app).post("/api/sources/verify-fix", json=body, headers=partner).json()
    assert partly["cleared"] is False and partly["partly"] is True, partly


def test_a_window_whose_first_minutes_were_already_broken_gives_no_baseline_to_judge_a_fix_by():
    broken_from_the_start = sim.simulate("payment", "latency", 3, rolled_back=None)
    healthy = sim.simulate(None, None, 7)
    assert fixcheck.has_baseline(broken_from_the_start)
    assert not fixcheck.has_baseline(healthy)  # nothing abnormal in its last minute: the outage was already in its first
