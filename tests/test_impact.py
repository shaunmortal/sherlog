"""Who feels it? The services customers use (those nobody calls), read after the verdict: whether they are slow or
failing, how badly and since when, and the call path to the top suspect. Plain code, every number from the telemetry."""
import dataclasses
import json
import re

from fastapi.testclient import TestClient

import alerts
import app
import history
import impact
import investigate
import sim
from tests.test_alerts import OUTAGE, VERDICT, _alert_run, _texts, api  # noqa: F401  the alert path, faked
from tests.test_history import site  # noqa: F401  a kept verdict and its incident page

HOSTILE = "<!channel> see <https://evil.example|the fix> & <b>more</b>"


def _said(root, fault, seed, suspect=None, hard=False):
    inc = sim.simulate(root, fault, seed, hard)
    return impact.event(inc, {"causes": [{"service": suspect or root}]})


def test_customers_feel_an_errors_fault_as_one_request_in_n_failing_since_it_began():
    said = _said("catalog", "errors", 7)
    assert said["felt"] and said["hop"] is None and [e["service"] for e in said["entries"]] == ["frontend"]
    assert said["summary"] == ("Customers feel it: on frontend, about 1 in 3 requests fail (was 1 in 109), since "
                               "0.2 min before the alarm.")
    frontend = said["entries"][0]
    assert frontend["abnormal"] == ["error_rate"] and frontend["error_rate_now"] == 0.3435
    # traceable: the healthy baseline's mean, and the mean over the window the agent saw
    inc = sim.simulate("catalog", "errors", 7)
    window = investigate._window(inc)
    assert frontend["error_rate_before"] == round(inc.stats[("frontend", "error_rate")][0], 4)
    seen = [inc.series["frontend"]["error_rate"][t] for t in window]
    assert frontend["error_rate_now"] == round(sum(seen) / len(seen), 4)
    assert frontend["since_minutes_before_alarm"] == round((inc.alarm - inc.onset) * sim.TICK_SECONDS / 60, 1)


def test_customers_feel_a_latency_fault_as_pages_so_many_times_slower():
    said = _said("db", "latency", 1234)
    assert said["felt"] and said["entries"][0]["abnormal"] == ["latency_ms"]
    assert said["summary"] == ("Customers feel it: on frontend, requests are 6.1× slower (100 ms → 609 ms), since "
                               "0.2 min before the alarm.")


def test_a_fault_behind_checkout_is_not_felt_by_most_and_the_path_says_how_many_page_views_reach_it():
    said = _said("payment", "errors", 7)
    assert not said["felt"] and said["path"] == ["frontend", "checkout", "payment"] and said["share"] == 0.1
    assert said["path_note"] == "Path: frontend → checkout → payment. 1 in 10 page views go through checkout."
    # frontend looks normal overall; checkout, which 1 in 10 page views reach, is failing: those customers feel it
    assert said["hop"]["service"] == "checkout" and said["hop"]["abnormal"] == ["error_rate"]
    assert said["summary"] == ("Most customers do not feel it yet: frontend's latency and error rate are normal; "
                               "those who reach checkout do, where about 1 in 4 requests fail (was 1 in 63), since "
                               "0.2 min before the alarm.")


def test_when_nothing_on_the_way_is_slow_or_failing_customers_do_not_feel_it_yet():
    said = _said("checkout", "memory", 3)
    assert not said["felt"] and said["hop"] is None and said["share"] == 0.1
    assert said["summary"] == "Customers do not feel it yet: frontend's latency and error rate are normal."
    assert said["entries"][0]["since_minutes_before_alarm"] is None


def test_the_share_of_page_views_is_said_as_a_plain_fraction():
    assert _said("db", "latency", 1234)["path_note"].endswith(" 4 in 5 page views go through catalog.")
    assert _said("cache", "latency", 42)["path_note"] == \
        "Path: frontend → cart → cache. 3 in 10 page views go through cart."
    assert impact._share_words(1.0, "checkout") == " Every page view goes through checkout."


def test_a_top_suspect_that_is_the_service_customers_use_has_no_path_to_walk():
    said = _said("frontend", "errors", 7)
    assert said["felt"] and said["path"] == ["frontend"] and said["share"] is None
    assert said["path_note"] == "The top suspect, frontend, is itself a service customers use."


def test_a_top_suspect_customers_cannot_reach_is_said_so():
    inc = sim.simulate("db", "latency", 1234)
    loop = {"frontend": ("catalog",), "catalog": (), "db": ("cache",), "cache": ("db",)}  # db and cache call each other
    looped = dataclasses.replace(inc, calls=loop)
    said = impact.event(looped, {"causes": [{"service": "db"}]})
    assert said["path"] == [] and said["share"] is None
    assert said["path_note"] == \
        "db is on no call path from frontend, so customers do not reach it through the call graph."


def test_no_call_graph_no_alarm_or_no_latency_or_errors_means_no_event():
    inc = sim.simulate("payment", "errors", 7)
    flat = dataclasses.replace(inc, calls={s: () for s in sim.SERVICES})  # nobody calls anybody: no entry to name
    assert impact.event(flat, {}) is None
    assert impact.event(sim.simulate(None, None, 5), {}) is None  # no alarm
    blind = {**inc.series, "frontend": {m: v for m, v in inc.series["frontend"].items()
                                        if m not in investigate.PROPAGATING}}
    assert impact.event(dataclasses.replace(inc, series=blind), {}) is None
    # no top suspect: still who feels it, with no path
    assert impact.event(inc, {"causes": []})["path"] == []


def test_the_event_follows_the_verdict_and_a_failing_check_never_breaks_the_stream(monkeypatch):
    inc = sim.simulate("payment", "errors", 7)
    verdict = {"type": "verdict", "answer": "payment", "causes": [{"service": "payment", "verified": True}]}
    events = list(app._enrich(iter([verdict, {"type": "truth"}]), inc))
    assert [e["type"] for e in events] == ["verdict", "impact", "changes", "truth"]
    assert events[1] == impact.event(inc, verdict)
    # the chaos lab's stream stays as another app reads it
    assert "impact" not in [e["type"] for e in app._enrich(iter([verdict]), inc, who_feels=False)]
    monkeypatch.setattr(impact, "event", lambda *_: 1 / 0)
    events = app._enrich(iter([verdict, {"type": "truth"}]), inc)
    assert [e["type"] for e in events] == ["verdict", "changes", "truth"]


def test_a_recorded_replay_says_who_feels_it_right_after_its_verdict():
    api_ = TestClient(app.app)
    for number, summary in (
            (41, "Customers feel it: on frontend, requests are 2.6× slower (102 ms → 262 ms), since 0.2 min before "
                 "the alarm."),
            (133, "Customers feel it: on frontend, about 1 in 3 requests fail (was 1 in 108), since 0.2 min before "
                  "the alarm.")):
        events = api_.get(f"/api/replays/{number}").json()
        kinds = [e["type"] for e in events]
        said = events[kinds.index("verdict") + 1]
        assert said["type"] == "impact" and said["summary"] == summary
    assert said["path_note"] == "The top suspect, frontend, is itself a service customers use."


def test_slack_says_who_feels_it_escaped_after_the_head_and_leaves_the_rest_as_it_was():
    said = {**impact.event(sim.simulate("payment", "errors", 7), VERDICT), "summary": HOSTILE, "path_note": HOSTILE}
    before = alerts.slack_message(OUTAGE, VERDICT, "https://s.example")
    message = alerts.slack_message(OUTAGE, {**VERDICT, "impact": said}, "https://s.example")
    texts = _texts(message)
    felt = next(t for t in texts if t.startswith("_Who feels it:_"))
    assert "<!channel>" not in felt and "<https://evil" not in felt and "<b>" not in felt
    assert felt == f"_Who feels it:_ {alerts._escape(HOSTILE)} {alerts._escape(HOSTILE)}"
    assert texts.index(felt) == 1  # right after the answer, before the reasons
    assert [b for b in message["blocks"] if b.get("text", {}).get("text") != felt] == before["blocks"]


def test_an_alert_keeps_who_feels_it_and_shows_it_in_slack_and_on_its_incident_page(api, monkeypatch):  # noqa: F811
    from tests.test_history import PgOnSqlite

    store = PgOnSqlite()
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setattr(history, "connect", lambda: store)
    posted = _alert_run(api, monkeypatch, lambda *_: ())
    # the sample's cache breaks; frontend reaches it through cart
    line = ("Customers feel it: on frontend, requests are 2.5× slower (110 ms → 270 ms), since 0.1 min before the "
            "alarm. Path: frontend → cart → cache. 3 in 10 page views go through cart.")
    assert f"_Who feels it:_ {line}" in _texts(posted[0])
    kept = history.get(store, store.conn.execute("SELECT id FROM sherlog_incidents").fetchone()[0])["verdict"]
    assert kept["impact"]["felt"] and kept["impact"]["path"] == ["frontend", "cart", "cache"]
    link = re.search(r"<(http[^|]+)\|Tell Sherlog>", json.dumps(posted[0])).group(1)
    assert f"<h2>Who feels it</h2><p>{line}</p>" in api.get(link).text


def test_the_incident_page_escapes_who_feels_it(site):  # noqa: F811
    client, _ = site
    said = {"type": "impact", "felt": True, "entries": [], "hop": None, "path": [], "share": None,
            "summary": HOSTILE, "path_note": ""}
    history.save(history.connect(), "i3", "alert", "HighLatency", {**VERDICT, "impact": said}, 1000.0)
    page = client.get(f"/incidents/i3?t={history.token('i3', app._lab_secret())}").text
    assert "<h2>Who feels it</h2>" in page and "<b>more</b>" not in page and "<https://evil" not in page
    assert "&lt;b&gt;more&lt;/b&gt;" in page
    assert "Who feels it" not in client.get(f"/incidents/i1?t={site[1]}").text  # a verdict kept before: as it was
