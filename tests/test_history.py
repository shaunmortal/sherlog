"""history.py on SQLite (the same plain SQL the live server runs on Postgres): no database server needed."""
import sqlite3

import pytest

import history

P = "?"  # SQLite's placeholder; Postgres (psycopg) uses %s
VERDICT = {"answer": "cache", "escalation": None, "causes": [{"service": "cache", "confidence": 0.9}]}


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.execute(history.SCHEMA)
    return conn


def test_a_verdict_is_kept_once_and_read_back(db):
    history.save(db, "i1", "alert", "HighLatency", VERDICT, 1000.0, P)
    history.save(db, "i1", "alert", "HighLatency", {"answer": "other"}, 2000.0, P)  # a retry changes nothing
    record = history.get(db, "i1", P)
    assert record["answer"] == "cache" and record["confidence"] == 0.9 and record["verdict"] == VERDICT
    assert record["created"] == 1000.0 and record["feedback"] is None
    assert history.get(db, "nope", P) is None


def test_feedback_records_right_or_wrong_and_what_it_really_was(db):
    history.save(db, "i1", "alert", "A", VERDICT, 1000.0, P)
    history.save(db, "i2", "alert", "B", {"answer": None, "escalation": "unsure", "causes": []}, 1001.0, P)
    assert history.give_feedback(db, "i1", False, "  db  " + "x" * 200, 1100.0, P)
    assert not history.give_feedback(db, "missing", True, None, 1100.0, P)
    record = history.get(db, "i1", P)
    assert record["feedback"] == "wrong" and record["actual"].startswith("db") and len(record["actual"]) == 80
    assert history.accuracy(db) == {"judged": 1, "right": 0, "handed_over": 1}


def test_only_a_signed_link_can_give_feedback():
    secret = b"s"
    assert history.token_ok("i1", history.token("i1", secret), secret)
    assert not history.token_ok("i1", history.token("i2", secret), secret)
    assert not history.token_ok("i1", "", secret) and not history.configured({})


# --- the incident page and its feedback, through the app, on SQLite --------------------------------------------

from fastapi.testclient import TestClient  # noqa: E402

import app  # noqa: E402


class PgOnSqlite:
    """A SQLite connection that takes psycopg's %s placeholders, as the app passes them."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.execute(history.SCHEMA)

    def execute(self, sql, params=()):
        return self.conn.execute(sql.replace("%s", "?"), params)


@pytest.fixture
def site(monkeypatch):
    store = PgOnSqlite()
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setenv("SHERLOG_LAB_SECRET", "lab-secret")
    monkeypatch.setattr(history, "connect", lambda: store)
    history.save(store, "i1", "alert", "HighLatency", {**VERDICT, "why_not": {"cart": "it calls cache"}}, 1000.0)
    return TestClient(app.app), history.token("i1", app._lab_secret())


def test_the_incident_page_opens_only_with_its_signed_link(site):
    api, t = site
    assert api.get("/incidents/i1").status_code == 404 and api.get("/incidents/i1?t=wrong").status_code == 404
    page = api.get(f"/incidents/i1?t={t}")
    assert page.status_code == 200 and "Root cause: <b>cache</b>" in page.text and "it calls cache" in page.text
    assert "<script" not in page.text  # a plain form under the site's strict content security policy


def test_feedback_is_recorded_once_and_the_page_says_so(site):
    api, t = site
    assert api.post("/incidents/i1/feedback", data={"t": t, "verdict": "maybe"}).status_code == 422
    assert api.post("/incidents/i1/feedback", data={"t": "forged", "verdict": "right"}).status_code == 404
    res = api.post("/incidents/i1/feedback", data={"t": t, "verdict": "wrong", "actual": "db"}, follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"].startswith("/incidents/i1?")
    page = api.get(res.headers["location"])
    assert "recorded as wrong (it was db)" in page.text and "<form" not in page.text


def test_the_incident_page_lists_what_changed_and_escapes_the_stores_names(site):
    api, _ = site
    rows = [{"service": "cache", "version": "cache-<script>x</script>", "tick": 80, "minutes_before_alarm": -1.5,
             "latest": True, "status": "after", "reason": "it went out after the outage began & <b>more</b>"}]
    history.save(history.connect(), "i2", "alert", "HighLatency", {**VERDICT, "changes": rows}, 1000.0)
    page = api.get(f"/incidents/i2?t={history.token('i2', app._lab_secret())}").text
    assert "<h2>What changed</h2>" in page and "<script" not in page and "<b>more</b>" not in page
    assert ("<li><b>cache cache-&lt;script&gt;x&lt;/script&gt;</b>: after it began, 1.5 min after the alarm. "
            "it went out after the outage began &amp; &lt;b&gt;more&lt;/b&gt;</li>") in page
    assert "What changed" not in api.get(f"/incidents/i1?t={site[1]}").text  # a verdict kept before: as it was
