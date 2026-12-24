"""alerts.py and POST /api/hooks/alertmanager, with a fake store, agent and Slack: no network, no key."""
import json
import re

import pytest
from fastapi.testclient import TestClient

import alerts
import app
import connect
import history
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
    monkeypatch.setattr(connect, "read_deploys", lambda *_: ())  # no store is reached: a test names its deploys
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


# --- what changed: the team's recent deploys, judged after the verdict (changes.py) ---------------------------------

OUTAGE = alerts.Outage(key="k", names=("HighLatency",))
ROLLBACK = {"service": "cache", "version": "cache-7d9f8c6b5", "tick": 80, "minutes_before_alarm": 5.5, "latest": False,
            "status": "rollback", "reason": "Sherlog's top suspect is cache and its citations passed the check: roll "
                                            "this back to the version before cache-7d9f8c6b5"}
DECOY = {"service": "email", "version": "email-5b6c7d8e9f", "tick": 85, "minutes_before_alarm": 3, "latest": True,
         "status": "cleared", "reason": "it stayed normal through the outage"}


def _texts(message):
    return [b["text"]["text"] for b in message["blocks"] if "text" in b]


def test_the_slack_report_says_what_changed_the_rollback_first_and_the_latest_deploy_cleared():
    before = alerts.slack_message(OUTAGE, VERDICT, "https://s.example")
    message = alerts.slack_message(OUTAGE, {**VERDICT, "changes": [DECOY, ROLLBACK]}, "https://s.example")
    texts = _texts(message)
    changed = next(t for t in texts if t.startswith("_What changed:_"))
    assert changed.splitlines()[1:] == [
        "• *roll back* `cache` `cache-7d9f8c6b5`, 5.5 min before the alarm: Sherlog's top suspect is cache and its "
        "citations passed the check: roll this back to the version before cache-7d9f8c6b5",
        "• *cleared* `email` `email-5b6c7d8e9f` (latest), 3 min before the alarm: it stayed normal through the outage"]
    # one block more, after the reasons against the other suspects; every other block and the summary as they were
    assert texts.index(changed) == next(i for i, t in enumerate(texts) if t.startswith("_Why not")) + 1
    others = [b for b in message["blocks"] if b.get("text", {}).get("text") != changed]
    assert others == before["blocks"] and message["text"] == before["text"]


def test_past_five_deploys_the_report_only_counts_them():
    many = [ROLLBACK] + [{**DECOY, "version": f"email-{i}"} for i in range(7)]
    changed = next(t for t in _texts(alerts.slack_message(OUTAGE, {**VERDICT, "changes": many}, "https://s"))
                   if t.startswith("_What changed:_"))
    assert len(changed.splitlines()) == 1 + alerts.CHANGES_SHOWN + 1 and changed.endswith("…and 3 more")


def test_with_no_deploys_the_slack_report_is_as_it_was():
    handed = {**VERDICT, "answer": None, "escalation": "unsure"}
    for verdict in (VERDICT, handed):
        assert alerts.slack_message(OUTAGE, {**verdict, "changes": []}, "https://s") == \
            alerts.slack_message(OUTAGE, verdict, "https://s")


def test_a_deploy_named_by_the_store_cannot_ping_the_channel_or_close_its_code():
    hostile = {**DECOY, "version": "email-<!channel>`&<https://evil.example|click>", "reason": "<!here> look"}
    text = json.dumps(alerts.slack_message(OUTAGE, {**VERDICT, "changes": [hostile]}, "https://s"))
    assert "<!channel>" not in text and "<!here>" not in text and "<https://evil" not in text
    assert "`email-&lt;!channel&gt;'&amp;&lt;https://evil.example|click&gt;`" in text and "&lt;!here&gt; look" in text


def _alert_run(api, monkeypatch, read_deploys):
    """One alert through the hook, the store's deploys from `read_deploys`; the Slack messages posted."""
    sample, posted = api.get("/api/sample-incident").json(), []
    monkeypatch.setattr(notify, "once", lambda key, seconds: True)
    monkeypatch.setattr(notify, "redis", lambda command: 1)
    monkeypatch.setattr(app, "_in_background", lambda work: work())
    monkeypatch.setattr(connect, "fetch_document", lambda source, end: sample)
    monkeypatch.setattr(connect, "read_deploys", read_deploys)
    monkeypatch.setattr(investigate, "incident_events", lambda inc, **_: iter([investigate.telemetry_event(inc), VERDICT]))
    monkeypatch.setattr(notify, "post_slack", lambda message: posted.append(message))
    assert _hook(api).json()["accepted"]
    return posted


def test_an_alert_says_what_changed_in_slack_and_on_its_incident_page(api, monkeypatch):
    from tests.test_history import PgOnSqlite

    store, asked = PgOnSqlite(), []
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setattr(history, "connect", lambda: store)
    # the sample's cache breaks first; the email deploy is the latest, out after cache's and before the alarm
    deploys = (sim.Deploy("cache", "cache-7d9f8c6b5", 80), sim.Deploy("email", "email-5b6c7d8e9f", 85))
    posted = _alert_run(api, monkeypatch,
                        lambda source, end, fetch, services: (asked.append((source.url, services)), deploys)[1])
    assert len(asked) == 1 and asked[0][0] == "https://p.example" and {"cache", "email"} <= set(asked[0][1])
    changed = next(t for t in _texts(posted[0]) if t.startswith("_What changed:_")).splitlines()
    assert changed[1].startswith("• *roll back* `cache` `cache-7d9f8c6b5`")
    assert changed[2].startswith("• *cleared* `email` `email-5b6c7d8e9f` (latest)")
    kept = history.get(store, store.conn.execute("SELECT id FROM sherlog_incidents").fetchone()[0])["verdict"]
    assert [(r["service"], r["status"]) for r in kept["changes"]] == [("email", "cleared"), ("cache", "rollback")]
    link = re.search(r"<(http[^|]+)\|Tell Sherlog>", json.dumps(posted[0])).group(1)
    page = api.get(link).text
    assert "<h2>What changed</h2>" in page
    assert "<b>cache cache-7d9f8c6b5</b>: roll back" in page and "<b>email email-5b6c7d8e9f</b>: cleared" in page


def test_a_store_that_cannot_say_what_changed_still_gets_the_verdict_to_slack(api, monkeypatch, caplog):
    def broken(*_):
        raise RuntimeError("kube-state-metrics answered nonsense")

    nothing = _alert_run(api, monkeypatch, lambda *_: ())
    failed = _alert_run(api, monkeypatch, broken)
    assert failed == nothing and "What changed" not in json.dumps(failed)
    assert "the what-changed check failed" in caplog.text


def test_text_the_model_or_the_alert_wrote_cannot_ping_the_channel_or_carry_a_link():
    planted = "cache is slow <!channel> see <https://evil.example|the fix> & more"
    verdict = {**VERDICT, "causes": [{**VERDICT["causes"][0], "reason": planted}],
               "why_not": {"cart": planted}, "ticket_note": planted, "customer_update": planted}
    outage = alerts.Outage(key="k", names=("Latency <!here>",))
    text = json.dumps(alerts.slack_message(outage, verdict, "https://s.example"))
    handed = json.dumps(alerts.slack_message(outage, {**verdict, "answer": None, "escalation": planted},
                                             "https://s.example"))
    for sent in (text, handed):
        assert "<!channel>" not in sent and "<!here>" not in sent and "<https://evil" not in sent
        assert "&lt;!channel&gt;" in sent and "&amp; more" in sent
