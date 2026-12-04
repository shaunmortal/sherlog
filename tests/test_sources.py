"""Monitoring stores an integration names: Sherlog's demo store, the checks on a named store (https only, public
addresses only, no redirects), and the endpoints that test a store and investigate from it."""
import socket
import time
import urllib.error

import pytest
from fastapi.testclient import TestClient

import app
import byo
import connect
import demoprom
import investigate
import notify
import sim

DEMO = "https://sherlog-jade.vercel.app" + demoprom.PATH
PARTNER = {"x-sherlog-key": "partner-secret", "x-sherlog-site": "a.atlassian.net"}
CONFIG = {"queries": {m: f"sum by (service) ({m})" for m in sim.METRICS}}


# --- the demo store -------------------------------------------------------------------------------------------

def test_the_demo_store_answers_as_prometheus_does_and_an_alarm_fires_at_the_moment_asked():
    at = 1_765_000_000.0
    answer = demoprom.answer(demoprom.QUERIES["latency_ms"], at - 600, at, at)
    assert answer["status"] == "success" and answer["data"]["resultType"] == "matrix"
    assert {r["metric"]["service"] for r in answer["data"]["result"]} == set(sim.SERVICES)
    assert answer["data"]["result"][0]["values"][-1][0] == at
    source = connect.Source(url=DEMO, queries=demoprom.QUERIES, simulated=True)  # as the server reads its demo store
    incident = byo.to_incident(byo.IncidentDoc.model_validate(
        connect.fetch_document(source, at, fetch=lambda url: demoprom.fetch(url, at))))
    assert incident.alarm is not None
    assert demoprom.truth(at)["root"] in sim.zscore_ranking(incident)[:3]


def test_the_demo_outage_holds_for_the_hour_and_changes_with_it():
    hour = 1_765_000_000 - 1_765_000_000 % demoprom.HOUR_SECONDS
    assert demoprom.scenario(hour) == demoprom.scenario(hour + demoprom.HOUR_SECONDS - 1)
    assert len({demoprom.scenario(hour + h * demoprom.HOUR_SECONDS)[:2] for h in range(12)}) > 3
    assert demoprom.answer("up", 0, 10, 10)["data"]["result"] == []  # an unknown query matches nothing


def test_the_demo_store_also_says_who_calls_whom_and_which_service_was_deployed_before_its_outage():
    at = 1_765_000_000.0
    graph = demoprom.instant(f"sum by (client, server) (increase({demoprom.GRAPH_METRIC}[1h])) > 0", at)
    assert graph["status"] == "success" and graph["data"]["resultType"] == "vector"
    edges = {(r["metric"]["client"], r["metric"]["server"]) for r in graph["data"]["result"]}
    assert edges == {(s, c) for s, callees in sim.CALLEES.items() for c in callees}  # the shop's own call graph
    assert all(float(r["value"][1]) > 0 for r in graph["data"]["result"])

    root, fault, seed = demoprom.scenario(at)
    fault_began = at - (sim.WINDOW_TICKS - 1 - sim.simulate(root, fault, seed).onset) * sim.TICK_SECONDS
    owned = 'kube_replicaset_created and on (namespace, replicaset) kube_replicaset_owner{owner_name="%s"}'
    sets = demoprom.instant(owned % root, at)["data"]["result"]
    assert all(r["metric"]["replicaset"].startswith(f"{root}-") and r["metric"]["namespace"] for r in sets)
    created = sorted(float(r["value"][1]) for r in sets)
    assert len(created) == 2 and created[1] == fault_began - demoprom.DEPLOY_LEAD_SECONDS  # deployed, then it broke
    assert created[0] < at - 24 * 3600                                                     # and one from days ago
    names = {r["metric"]["replicaset"] for r in sets}
    assert len(names) == 2                                                                 # each its own name,
    assert names == {r["metric"]["replicaset"] for r in demoprom.instant(owned % root, at + 30)["data"]["result"]}
    other = next(s for s in sim.SERVICES if s != root)
    healthy = demoprom.instant(owned % other, at)["data"]["result"]
    assert len(healthy) == 1 and float(healthy[0]["value"][1]) < at - 24 * 3600  # no deploy before the outage
    assert len(demoprom.instant("kube_replicaset_created", at)["data"]["result"]) == len(sim.SERVICES) + 1
    assert demoprom.instant("up", at)["data"] == {"resultType": "vector", "result": []}  # anything else: nothing


def test_the_demo_stores_instant_query_is_served_as_prometheus_serves_it(api):
    now = time.time()
    path = demoprom.PATH + "/api/v1/query"
    res = api.get(path, params={"query": demoprom.GRAPH_METRIC, "time": f"{now:.3f}"})
    assert res.status_code == 200 and res.json()["data"]["resultType"] == "vector" and res.json()["data"]["result"]
    assert api.get(path, params={"query": demoprom.DEPLOY_METRIC}).json()["data"]["result"]  # no time: now
    assert api.get(path, params={"query": "up", "time": now - 2 * 24 * 3600}).status_code == 422


# --- a named store ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("url", ["http://prom.example.com", "https://user:pw@prom.example.com", "ftp://x", "https://"])
def test_a_named_store_must_be_plain_https(url):
    with pytest.raises(ValueError, match="https"):
        connect.source_from_request(url, CONFIG, None)


def test_a_named_store_needs_a_query_for_every_metric_and_a_well_formed_call_graph():
    with pytest.raises(ValueError, match="cpu_pct"):
        connect.source_from_request("https://prom.example.com", {"queries": {"latency_ms": "x"}}, None)
    with pytest.raises(ValueError, match="calls"):
        connect.source_from_request("https://prom.example.com", {**CONFIG, "calls": {"a": "b"}}, None)
    source = connect.source_from_request("https://prom.example.com/", CONFIG, "tok")
    assert source.url == "https://prom.example.com" and source.token == "tok"


@pytest.mark.parametrize("address", ["10.0.0.5", "127.0.0.1", "169.254.169.254", "192.168.1.9", "::1", "fd00::1"])
def test_a_store_that_resolves_inside_is_never_queried(monkeypatch, address):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(family, 1, 6, "", (address, 443))])
    opened = []
    monkeypatch.setattr(connect._OPENER, "open", lambda *a, **k: opened.append(a))
    get = connect.safe_fetch(connect.source_from_request("https://prom.example.com", CONFIG, None))
    with pytest.raises(ValueError, match="not a public address"):
        get("https://prom.example.com/api/v1/query_range?query=x")
    assert opened == []


def test_a_redirect_from_a_store_is_refused(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, 1, 6, "", ("93.184.216.34", 443))])

    def redirect(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 302, "Found", {}, None)

    monkeypatch.setattr(connect._OPENER, "open", redirect)
    get = connect.safe_fetch(connect.source_from_request("https://prom.example.com", CONFIG, None))
    with pytest.raises(ValueError, match="redirect"):
        get("https://prom.example.com/api/v1/query_range?query=x")


# --- the endpoints ---------------------------------------------------------------------------------------------

@pytest.fixture
def api():
    return TestClient(app.app)


@pytest.fixture
def jobs(monkeypatch):
    """Live mode, shared state and a scripted agent, as the job tests use them."""
    from tests.test_api import _FakeRedis, _fake_investigation
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setattr(app, "_runs_by_ip", {})
    monkeypatch.setattr(app, "_runs_today", {"day": "", "count": 0})
    monkeypatch.setattr(investigate, "incident_events", _fake_investigation)
    monkeypatch.setenv("KV_REST_API_URL", "https://r.example")
    monkeypatch.setenv("KV_REST_API_TOKEN", "t")
    monkeypatch.setattr(notify, "redis", _FakeRedis())
    monkeypatch.setattr(app, "_in_background", lambda work: work())


def test_checking_the_demo_store_finds_its_services_and_its_alarm_with_no_key(api):
    res = api.post("/api/sources/check", json={"source": {"url": DEMO}})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["demo"] and body["alarm"] and set(body["services"]) == set(sim.SERVICES) and body["abnormal"]


def test_only_a_trusted_integration_may_name_its_own_store(api, monkeypatch):
    monkeypatch.setenv("SHERLOG_PARTNER_KEY", "partner-secret")
    named = {"source": {"url": "https://prom.example.com", "config": CONFIG}}
    assert api.post("/api/sources/check", json=named).status_code == 403
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, 1, 6, "", ("10.1.2.3", 443))])
    refused = api.post("/api/sources/check", json=named, headers=PARTNER)
    assert refused.status_code == 502 and "not a public address" in refused.json()["detail"]


def test_an_incident_more_than_a_day_old_is_refused(api):
    old = {"source": {"url": DEMO}, "end": time.time() - 2 * 24 * 3600}
    assert api.post("/api/sources/check", json=old).status_code == 422


def test_a_job_investigates_straight_from_the_demo_store(api, jobs):
    started = api.post("/api/jobs/investigate-source", json={"source": {"url": DEMO}, "model": "haiku"})
    assert started.status_code == 202, started.text
    body = started.json()
    assert body["demo"] and body["job"]
    events = api.get("/api/jobs/events", params={"job": body["job"], "start": 0}).json()["events"]
    assert [e["type"] for e in events][-1] == "agent_end" and any(e["type"] == "verdict" for e in events)
    assert set(api.get(demoprom.PATH + "/truth", params={"at": body["end"]}).json()) == {"root", "fault"}


def test_a_store_with_its_own_service_names_and_no_call_graph_is_read_as_independent_services():
    at = 1_765_000_000.0
    names = {"orders-api": "frontend", "billing": "payment", "search": "catalog"}

    def own_names(url):
        answer = demoprom.fetch(url, at)
        mine = {v: k for k, v in names.items()}
        kept = [{**r, "metric": {"service": mine[r["metric"]["service"]]}}
                for r in answer["data"]["result"] if r["metric"]["service"] in mine]
        return {**answer, "data": {**answer["data"], "result": kept}}

    doc = connect.fetch_document(connect.Source(url=DEMO, queries=demoprom.QUERIES), at, fetch=own_names)
    assert doc["calls"] == {"billing": [], "orders-api": [], "search": []}
    assert set(doc["series"]) == set(names)
    byo.to_incident(byo.IncidentDoc.model_validate(doc))  # accepted as an upload is


def test_a_series_without_the_service_label_is_refused_with_a_reason_not_a_crash():
    at = 1_765_000_000.0

    def unlabelled(url):
        answer = demoprom.fetch(url, at)
        first, *rest = answer["data"]["result"]
        return {**answer, "data": {**answer["data"], "result": [{**first, "metric": {}}, *rest]}}

    with pytest.raises(ValueError, match="no 'service' label"):
        connect.fetch_document(connect.Source(url=DEMO, queries=demoprom.QUERIES), at, fetch=unlabelled)
