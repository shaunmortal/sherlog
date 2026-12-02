"""notify.py (Slack out, Upstash Redis guards) and POST /api/slack/test, with fakes: no network."""
import json

import pytest
from fastapi.testclient import TestClient

import app
import notify

SLACK = {"SHERLOG_SLACK_WEBHOOK_URL": "https://hooks.slack.com/services/T/B/x"}
REDIS = {"KV_REST_API_URL": "https://r.example", "KV_REST_API_TOKEN": "t"}


def _recorder(answer: bytes = b"ok"):
    sent = []

    def send(request):
        sent.append(request)
        return answer
    return send, sent


def test_a_slack_message_is_posted_as_json_to_the_configured_webhook():
    send, sent = _recorder()
    notify.post_slack({"text": "hi"}, SLACK, send)
    (request,) = sent
    assert request.full_url == SLACK["SHERLOG_SLACK_WEBHOOK_URL"] and request.get_method() == "POST"
    assert json.loads(request.data) == {"text": "hi"} and request.get_header("Content-type") == "application/json"


def test_no_webhook_or_a_non_slack_url_is_refused_before_anything_is_sent():
    send, sent = _recorder()
    for env in ({}, {"SHERLOG_SLACK_WEBHOOK_URL": "https://evil.example/hook"}):
        assert not notify.slack_configured(env)
        with pytest.raises(ValueError):
            notify.post_slack({"text": "hi"}, env, send)
    assert sent == []


def test_once_claims_a_key_for_every_instance_through_redis():
    send, sent = _recorder(b'{"result": "OK"}')
    assert notify.once("x", 60, REDIS, send)
    assert json.loads(sent[0].data) == ["SET", "sherlog:x", "1", "NX", "EX", 60]
    assert sent[0].get_header("Authorization") == "Bearer t"
    assert not notify.once("x", 60, REDIS, _recorder(b'{"result": null}')[0])
    with pytest.raises(RuntimeError):
        notify.once("x", 60, REDIS, _recorder(b'{"error": "WRONGPASS"}')[0])


@pytest.fixture
def api():
    return TestClient(app.app)


def test_the_slack_test_needs_slack_and_redis(api, monkeypatch):
    monkeypatch.delenv("SHERLOG_SLACK_WEBHOOK_URL", raising=False)
    assert api.post("/api/slack/test").status_code == 503
    monkeypatch.setenv("SHERLOG_SLACK_WEBHOOK_URL", SLACK["SHERLOG_SLACK_WEBHOOK_URL"])
    monkeypatch.delenv("KV_REST_API_URL", raising=False)
    assert "Redis" in api.post("/api/slack/test").json()["detail"]


def test_the_slack_test_sends_once_an_hour_and_hides_slack_errors(api, monkeypatch):
    for k, v in {**SLACK, **REDIS}.items():
        monkeypatch.setenv(k, v)
    posted, claims = [], iter([True, False, True])
    monkeypatch.setattr(notify, "once", lambda key, seconds: next(claims))
    monkeypatch.setattr(notify, "post_slack", lambda message: posted.append(message))
    assert api.post("/api/slack/test").json() == {"sent": True} and posted == [app.SLACK_TEST_MESSAGE]
    assert api.post("/api/slack/test").status_code == 429 and len(posted) == 1

    def broken(message):
        raise OSError("hooks.slack.com said no: secret-details")
    monkeypatch.setattr(notify, "post_slack", broken)
    res = api.post("/api/slack/test")
    assert res.status_code == 502 and "secret-details" not in res.text
