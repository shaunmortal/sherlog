"""connect.py: Sherlog querying a team's own Prometheus-compatible store, against a fake store (no network)."""
import json
import urllib.parse

import pytest

import byo
import connect
import sim

END = 1_733_100_000.0
QUERIES = {m: f'sum by (service) (sherlog_{m}{{env="prod"}})' for m in sim.METRICS}
CONFIG = json.dumps({"queries": QUERIES})


def _store(inc: sim.Incident, label: str = "service"):
    """A fake query_range endpoint serving the incident's telemetry, one tick every 5 s up to END."""
    asked = []

    def fetch(url: str) -> dict:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        asked.append(query)
        metric = next(m for m, q in QUERIES.items() if q == query["query"][0])
        start, end = float(query["start"][0]), float(query["end"][0])
        result = []
        for service in inc.services:
            values = inc.series[service][metric]
            points = [(END - (sim.WINDOW_TICKS - 1 - k) * sim.TICK_SECONDS, v) for k, v in enumerate(values)]
            points = [(points[0][0] - sim.TICK_SECONDS, values[0]), *points, (END + sim.TICK_SECONDS, values[-1])]
            result.append({"metric": {label: service},
                           "values": [[t, str(v)] for t, v in points if start <= t <= end]})
        return {"status": "success", "data": {"resultType": "matrix", "result": result}}

    return fetch, asked


def test_no_store_configured_means_none_and_a_wrong_config_says_what_is_wrong():
    assert connect.source_from_env({}) is None
    with pytest.raises(ValueError, match="https://"):
        connect.source_from_env({"SHERLOG_PROM_URL": "ftp://x", "SHERLOG_PROM_CONFIG": CONFIG})
    with pytest.raises(ValueError, match="memory_mb"):
        connect.source_from_env({"SHERLOG_PROM_URL": "https://p.example", "SHERLOG_PROM_CONFIG": json.dumps(
            {"queries": {m: q for m, q in QUERIES.items() if m != "memory_mb"}})})
    with pytest.raises(ValueError, match="not valid JSON"):
        connect.source_from_env({"SHERLOG_PROM_URL": "https://p.example", "SHERLOG_PROM_CONFIG": "{"})


def test_a_configured_store_reads_its_queries_token_and_graph():
    source = connect.source_from_env({"SHERLOG_PROM_URL": "https://p.example/", "SHERLOG_PROM_TOKEN": "t",
                                      "SHERLOG_PROM_CONFIG": json.dumps({"queries": QUERIES, "service_label": "app",
                                                                         "calls": {"a": ["b"], "b": []}})})
    assert source.url == "https://p.example" and source.token == "t" and source.service_label == "app"
    assert dict(source.queries) == QUERIES and dict(source.calls) == {"a": ["b"], "b": []}


def test_a_query_url_asks_for_the_window_at_the_tick():
    source = connect.Source(url="https://p.example", queries=QUERIES)
    url = connect.query_url(source, 'rate(x{a="b"}[1m])', 100.0, 700.0)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert url.startswith("https://p.example/api/v1/query_range?")
    assert query == {"query": ['rate(x{a="b"}[1m])'], "start": ["100.000"], "end": ["700.000"], "step": ["5s"]}


def test_the_store_becomes_the_same_document_an_upload_is():
    inc = sim.simulate("cache", "latency", 5)
    fetch, asked = _store(inc)
    doc = connect.fetch_document(connect.Source(url="https://p.example", queries=QUERIES), END, fetch)
    back = byo.to_incident(byo.IncidentDoc.model_validate(doc))
    assert len(asked) == len(sim.METRICS)  # one query per metric
    assert {float(q["end"][0]) - float(q["start"][0]) for q in asked} == {connect.WINDOW_SECONDS + 2 * sim.TICK_SECONDS}
    assert back.alarm == inc.alarm and sim.zscore_ranking(back) == sim.zscore_ranking(inc)


def test_a_store_with_its_own_services_and_graph():
    inc = sim.simulate("cache", "latency", 5)
    fetch, _ = _store(inc, label="app")
    calls = {s: list(inc.callees[s]) for s in inc.services}
    doc = connect.fetch_document(connect.Source(url="https://p.example", queries=QUERIES, service_label="app",
                                                calls=calls), END, fetch)
    assert doc["calls"] == calls and set(doc["series"]) == set(inc.services)
