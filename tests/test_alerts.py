"""alerts.py and POST /api/hooks/alertmanager, with a fake store, agent and Slack: no network, no key."""
import json

import pytest
from fastapi.testclient import TestClient

import alerts
import app
import connect
import investigate
import notify
import sim

SECRET = "hook-secret"
QUERIES = {m: f"q_{m}" for m in sim.METRICS}
ENV = {"SHERLOG_HOOK_SECRET": SECRET, "SHERLOG_PROM_URL": "https://p.example",
       "SHERLOG_PROM_CONFIG": json.dumps({"queries": QUERIES}), "ANTHROPIC_API_KEY": "test-key-not-real",
       "SHERLOG_SLACK_WEBHOOK_URL": "https://hooks.slack.com/services/T/B/x",
       "KV_REST_API_URL": "https://r.example", "KV_REST_API_TOKEN": "t"}
FIRING = {"version": "4", "status": "firing", "groupKey": "{}:{alertname=\"HighLatency\"}", "receiver": "sherlog",
          "alerts": [{"status": "firing", "labels": {"alertname": "HighLatency", "service": "cart"},
                      "startsAt": "2026-12-02T10:00:00Z", "fingerprint": "abc"}]}
VERDICT = {"type": "verdict", "answer": "cache", "escalation": None, "ticket_note": "cache is slow (c2).",
           "customer_update": "Checkout is slow.", "update_flags": [],
           "causes": [{"service": "cache", "confidence": 0.9, "reason": "cache latency up first", "verified": True}],
           "why_not": {"cart": "it calls cache, so its latency_ms can come from cache"},
           "blast": {"abnormal": ["cache", "cart"], "explained": ["cache", "cart"]}}


def test_a_resolved_notice_is_no_outage_and_one_group_is_one_outage():
    assert alerts.outage_of(alerts.AlertmanagerPayload.model_validate({**FIRING, "status": "resolved",
        "alerts": [{**FIRING["alerts"][0], "status": "resolved"}]})) is None
    a = alerts.outage_of(alerts.AlertmanagerPayload.model_validate(FIRING))
    b = alerts.outage_of(alerts.AlertmanagerPayload.model_validate({**FIRING, "alerts": FIRING["alerts"] * 2}))
    assert a.key == b.key and a.names == ("HighLatency",)


def test_the_slack_report_carries_the_answer_its_proof_and_the_drafts():
    outage = alerts.Outage(key="k", names=("HighLatency",))
    text = json.dumps(alerts.slack_message(outage, VERDICT, "https://s.example"))
    for part in ("Root cause: `cache`", "90% sure", "explains 2 of the 2", "Why not the others",
                 "it calls cache", "Ticket note (draft)", "draft for a person to send"):
        assert part in text
    handed = alerts.slack_message(outage, {**VERDICT, "answer": None, "escalation": "confidence 60% is below 80%"},
                                  "https://s.example")
    assert "Handed to a person" in json.dumps(handed) and "First suspect" in json.dumps(handed)
    failed = alerts.slack_message(outage, None, "https://s.example", "the store did not answer")
    assert "could not investigate" in json.dumps(failed) and "did not answer" in json.dumps(failed)


@pytest.fixture
def api(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    return TestClient(app.app)


def _hook(api, body=FIRING, token=SECRET):
    return api.post("/api/hooks/alertmanager", json=body, headers={"Authorization": f"Bearer {token}"})


def test_the_hook_is_off_without_a_secret_and_refuses_a_wrong_one(api, monkeypatch):
    assert _hook(api, token="nope").status_code == 401
    monkeypatch.delenv("SHERLOG_HOOK_SECRET")
    assert _hook(api).status_code == 503


def test_the_hook_needs_a_metrics_store(api, monkeypatch):
    monkeypatch.delenv("SHERLOG_PROM_URL")
    assert "SHERLOG_PROM_URL" in _hook(api).json()["detail"]


def test_a_firing_alert_is_investigated_once_and_reported_to_slack(api, monkeypatch):
    sample = api.get("/api/sample-incident").json()
    claimed, posted, ran = set(), [], []
    monkeypatch.setattr(notify, "once", lambda key, seconds: not (key in claimed or claimed.add(key)))
    monkeypatch.setattr(notify, "redis", lambda command: 1)  # the day's first run
    monkeypatch.setattr(app, "_in_background", lambda work: (ran.append(1), work()))
    monkeypatch.setattr(connect, "fetch_document", lambda source, end: sample)
    monkeypatch.setattr(investigate, "incident_events", lambda inc, **_: iter([investigate.telemetry_event(inc), VERDICT]))
    monkeypatch.setattr(notify, "post_slack", lambda message: posted.append(message))
    first = _hook(api)
    assert first.status_code == 202 and first.json()["accepted"] and len(ran) == 1
    assert "Root cause: `cache`" in json.dumps(posted[0])
    again = _hook(api)
    assert again.json() == {"accepted": False, "reason": "this outage is already being investigated"}
    assert len(ran) == 1 and len(posted) == 1


def test_a_failed_investigation_still_tells_the_channel(api, monkeypatch):
    posted = []
    monkeypatch.setattr(notify, "once", lambda key, seconds: True)
    monkeypatch.setattr(notify, "redis", lambda command: 1)
    monkeypatch.setattr(app, "_in_background", lambda work: work())

    def down(source, end):
        raise OSError("connection refused at 10.0.0.3:9090")
    monkeypatch.setattr(connect, "fetch_document", down)
    monkeypatch.setattr(notify, "post_slack", lambda message: posted.append(message))
    assert _hook(api).json()["accepted"]
    text = json.dumps(posted[0])
    assert "could not investigate" in text and "10.0.0.3" not in text  # internals stay in the log


def test_the_day_cap_holds_across_instances(api, monkeypatch):
    monkeypatch.setattr(notify, "once", lambda key, seconds: True)
    monkeypatch.setattr(notify, "redis", lambda command: app.ALERT_RUNS_PER_DAY + 1)
    monkeypatch.setattr(app, "_in_background", lambda work: pytest.fail("must not run"))
    assert _hook(api).json()["reason"] == "today's alert investigations are used up"
