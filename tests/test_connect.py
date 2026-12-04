"""connect.py: Sherlog querying a team's own Prometheus-compatible store, against a fake store (no network)."""
import json
import urllib.parse

import pytest

import byo
import connect
import fixcheck
import investigate
import sim

END = 1_733_100_000.0
QUERIES = {m: f'sum by (service) (sherlog_{m}{{env="prod"}})' for m in sim.METRICS}
CONFIG = json.dumps({"queries": QUERIES})


def _serve(series: dict[str, dict[str, list[float]]], label: str = "service"):
    """A fake query_range endpoint over readings by service and metric, one tick every 5 s up to END; a metric a
    service lacks has no series."""
    asked = []

    def fetch(url: str) -> dict:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        asked.append(query)
        metric = next(m for m, q in QUERIES.items() if q == query["query"][0])
        start, end = float(query["start"][0]), float(query["end"][0])
        result = []
        for service, metrics in series.items():
            if metric not in metrics:
                continue
            values = metrics[metric]
            points = [(END - (sim.WINDOW_TICKS - 1 - k) * sim.TICK_SECONDS, v) for k, v in enumerate(values)]
            points = [(points[0][0] - sim.TICK_SECONDS, values[0]), *points, (END + sim.TICK_SECONDS, values[-1])]
            result.append({"metric": {label: service},
                           "values": [[t, str(v)] for t, v in points if start <= t <= end]})
        return {"status": "success", "data": {"resultType": "matrix", "result": result}}

    return fetch, asked


def _store(inc: sim.Incident, label: str = "service"):
    """A fake query_range endpoint serving the incident's telemetry."""
    return _serve({s: {m: inc.series[s][m] for m in sim.METRICS} for s in inc.services}, label)


def _flat(value: float) -> list[float]:
    return [value] * sim.WINDOW_TICKS


# a team's store as real ones are: the database reports no HTTP latency or errors, the API's CPU is summed over
# its cores, and the database's 100 MB of memory grows by 5 MB, under the simulator's fixed 6 MB floor
TEAM = {"api": {"latency_ms": _flat(20.0), "error_rate": _flat(0.0), "cpu_pct": _flat(250.0), "memory_mb": _flat(300.0)},
        "db": {"cpu_pct": _flat(40.0), "memory_mb": [100.0] * 80 + [105.0] * 40}}
TEAM_CALLS = {"api": ["db"], "db": []}


def _read(series: dict, simulated: bool = False) -> sim.Incident:
    source = connect.Source(url="https://p.example", queries=QUERIES, calls=TEAM_CALLS, simulated=simulated)
    return byo.to_incident(byo.IncidentDoc.model_validate(connect.fetch_document(source, END, _serve(series)[0])))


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
    doc = connect.fetch_document(connect.Source(url="https://p.example", queries=QUERIES, simulated=True), END, fetch)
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


def test_a_teams_store_where_a_service_lacks_some_metrics_is_accepted_and_investigated():
    fetch, _ = _serve(TEAM)
    doc = connect.fetch_document(connect.Source(url="https://p.example", queries=QUERIES, calls=TEAM_CALLS), END, fetch)
    assert doc["metrics"] == ["latency_ms", "error_rate", "cpu", "memory"] and list(doc["series"]["db"]) == ["cpu", "memory"]
    inc = byo.to_incident(byo.IncidentDoc.model_validate(doc))
    assert inc.alarm is not None
    assert sim.zscore_ranking(inc)[0] == "db" and investigate.graph_ranking(inc)[0] == "db"
    call = investigate.run_tool(inc, "get_metric", {"service": "db", "metric": "latency_ms"}, "c1")
    assert not call.error and call.text.endswith("db does not report latency_ms; it reports cpu, memory")


def test_a_teams_cpu_past_100_is_kept_and_its_cpu_and_memory_get_no_simulator_floor():
    team = _read(TEAM)
    assert set(team.series["api"]["cpu"]) == {250.0}
    assert team.stats[("db", "memory")] == (100.0, 1.0)  # flat: 1% of its level, not the simulator's 6 MB
    simulated = _read(TEAM, simulated=True)  # the demo store's reading: the simulator's cap and floors
    assert set(simulated.series["api"]["cpu_pct"]) == {100.0}
    assert simulated.stats[("db", "memory_mb")] == (100.0, 6.0)
    assert simulated.alarm is None and team.alarm is not None


def test_a_service_or_metric_with_no_data_is_left_out_and_a_store_with_none_is_refused():
    nan = {**TEAM, "api": {**TEAM["api"], "latency_ms": [float("nan")] * sim.WINDOW_TICKS}}  # idle: 0/0
    proxy = {**TEAM, "edge": {}}  # in the graph, nothing in the store: its caller calls what it called
    assert "latency_ms" not in _read(nan).series["api"]
    source = connect.Source(url="https://p.example", queries=QUERIES,
                            calls={"web": ["edge"], "edge": ["api"], "api": ["db"], "db": []})
    doc = connect.fetch_document(source, END, _serve({**proxy, "web": TEAM["api"]})[0])
    assert doc["calls"] == {"web": ["api"], "api": ["db"], "db": []}
    # two left out in a row, calling each other: still bridged, each callee once
    loop = {"web": ["edge"], "edge": ["lb", "api"], "lb": ["edge", "db", "api"], "api": ["db"], "db": []}
    doc = connect.fetch_document(connect.Source(url="https://p.example", queries=QUERIES, calls=loop), END,
                                 _serve({**TEAM, "web": TEAM["api"]})[0])
    assert doc["calls"] == {"web": ["db", "api"], "api": ["db"], "db": []}
    with pytest.raises(ValueError, match="no data: none of the queries returned a series"):
        connect.fetch_document(connect.Source(url="https://p.example", queries=QUERIES), END, _serve({})[0])


def test_the_fix_is_not_cleared_while_a_reading_the_incident_had_is_no_longer_reported():
    before = _read(TEAM)
    after = _read({"api": TEAM["api"], "db": {"cpu_pct": _flat(40.0)}})
    assert fixcheck.still_abnormal(before, after) == ["db memory (no data now)"]
    assert fixcheck.still_abnormal(before, _read({**TEAM, "db": {**TEAM["db"], "memory_mb": _flat(100.0)}})) == []
