"""Did the fix work? After a rollback, the last minute of readings against the incident's own healthy baseline;
for Sherlog's demo store, this hour's outage replayed with the service rolled back, as the lab's proof does."""
import time

from fastapi.testclient import TestClient

import app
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
