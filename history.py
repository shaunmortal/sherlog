"""Incident history in the team's Postgres (Neon through the Vercel Marketplace; DATABASE_URL): every verdict
Sherlog reports is kept, with the team's feedback on it, so its accuracy on *their* outages can be read over time.

The SQL is deliberately plain (text, real, no JSON types), so the tests run it on SQLite with no database server.
A feedback link carries an HMAC of the incident id, so only someone given the link can answer it."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from collections.abc import Mapping

TABLE = "sherlog_incidents"
SCHEMA = f"""CREATE TABLE IF NOT EXISTS {TABLE} (
    id TEXT PRIMARY KEY,
    created REAL NOT NULL,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    answer TEXT,
    escalation TEXT,
    confidence REAL,
    verdict TEXT NOT NULL,
    feedback TEXT,
    actual TEXT,
    feedback_at REAL)"""
COLUMNS = ("id", "created", "source", "title", "answer", "escalation", "confidence", "verdict", "feedback",
           "actual", "feedback_at")
MAX_ACTUAL_CHARS = 80


def configured(env: Mapping[str, str] = os.environ) -> bool:
    return bool(env.get("DATABASE_URL"))


def connect(env: Mapping[str, str] = os.environ):
    """A Postgres connection (autocommit), schema ensured. Only the live server needs the driver."""
    import psycopg

    conn = psycopg.connect(env["DATABASE_URL"], autocommit=True, connect_timeout=10)
    conn.execute(SCHEMA)
    return conn


def token(incident_id: str, secret: bytes) -> str:
    return hmac.new(secret, f"feedback:{incident_id}".encode(), hashlib.sha256).hexdigest()[:32]


def token_ok(incident_id: str, given: str, secret: bytes) -> bool:
    return hmac.compare_digest(token(incident_id, secret), given or "")


def save(conn, incident_id: str, source: str, title: str, verdict: dict | None, now: float, p: str = "%s") -> None:
    """Keep one reported verdict (or the absence of one); a second save of the same id changes nothing."""
    causes = (verdict or {}).get("causes") or []
    row = (incident_id, now, source, title[:200], (verdict or {}).get("answer"), (verdict or {}).get("escalation"),
           causes[0].get("confidence") if causes else None, json.dumps(verdict or {}))
    conn.execute(f"INSERT INTO {TABLE} (id, created, source, title, answer, escalation, confidence, verdict) "
                 f"VALUES ({', '.join([p] * 8)}) ON CONFLICT (id) DO NOTHING", row)


def give_feedback(conn, incident_id: str, right: bool, actual: str | None, now: float, p: str = "%s") -> bool:
    """Record the team's answer: was Sherlog right, and if not, what was. False if there is no such incident."""
    actual = (actual or "").strip()[:MAX_ACTUAL_CHARS] or None
    cur = conn.execute(f"UPDATE {TABLE} SET feedback = {p}, actual = {p}, feedback_at = {p} WHERE id = {p}",
                       ("right" if right else "wrong", actual, now, incident_id))
    return cur.rowcount == 1


def get(conn, incident_id: str, p: str = "%s") -> dict | None:
    row = conn.execute(f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE id = {p}", (incident_id,)).fetchone()
    if row is None:
        return None
    record = dict(zip(COLUMNS, row))
    return {**record, "verdict": json.loads(record["verdict"])}


def accuracy(conn) -> dict:
    """How the team judged Sherlog's answers: judged, right, and how many it handed over."""
    judged, right, handed = conn.execute(
        f"SELECT COUNT(feedback), COALESCE(SUM(CASE WHEN feedback = 'right' THEN 1 ELSE 0 END), 0), "
        f"COALESCE(SUM(CASE WHEN answer IS NULL THEN 1 ELSE 0 END), 0) FROM {TABLE}").fetchone()
    return {"judged": int(judged), "right": int(right), "handed_over": int(handed)}
