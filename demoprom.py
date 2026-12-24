"""Sherlog's demo monitoring: a Prometheus-compatible `query_range` over the simulated shop, so anyone can connect
a "monitoring store" and watch an incident investigate itself without a Prometheus of their own (the Jira app's
settings offer it in one click). Each hour has its own outage, a service and a fault drawn from the hour, and it is
always in progress at the moment asked about: the 10 minutes before `end` are the simulator's 10 minutes, its last
tick at `end`. The agent reads it only as any store is read, through connect.py; the truth is a separate call.

The store also answers two instant queries, as a team's store does with service-graph metrics and kube-state-metrics
in it: who calls whom, and when each service's ReplicaSets were created. In the demo an outage follows a deploy of
its service, so the Jira app can show the call graph it found by itself and the deploy to roll back (`instant`).
"""
from __future__ import annotations

import random
import urllib.parse

import sim

PATH = "/demo/prometheus"
QUERIES = {m: f"sherlog_demo_{m}" for m in sim.METRICS}  # one PromQL name per metric, one series per service
CONFIG = {"queries": QUERIES, "service_label": "service"}  # no calls: the shop's own call graph
HOUR_SECONDS = 3600
MAX_SEED_TRIES = 20  # a seed whose fault raises no alarm is skipped; the next one is tried
GRAPH_METRIC = "traces_service_graph_request_total"  # an OpenTelemetry or Tempo service graph: labels client, server
DEPLOY_METRIC = "kube_replicaset_created"            # kube-state-metrics: a ReplicaSet's creation time, unix seconds
NAMESPACE = "shop"
DEPLOY_LEAD_SECONDS = 240             # the hour's broken service was deployed this long before its fault began
LAST_GOOD_SECONDS = 3 * 24 * 3600     # every service's earlier ReplicaSet is this old when the hour starts
HASH_LETTERS = "bcdfghjklmnpqrstvwxz2456789"  # what Kubernetes writes a pod-template-hash in


def scenario(at: float) -> tuple[str, str, int]:
    """The hour's outage: (root, fault, seed), the same all hour, a different one the next."""
    hour = int(at // HOUR_SECONDS)
    rng = random.Random(f"sherlog-demo:{hour}")
    root, fault = rng.choice(sim.SERVICES), rng.choice(sorted(sim.FAULTS))
    for seed in range(hour * MAX_SEED_TRIES, (hour + 1) * MAX_SEED_TRIES):
        if sim.simulate(root, fault, seed).alarm is not None:
            return root, fault, seed
    return root, fault, hour * MAX_SEED_TRIES  # ponytail: never seen without an alarm; the alarm check reports it


def _incident(at: float) -> sim.Incident:
    root, fault, seed = scenario(at)
    return sim.simulate(root, fault, seed)


def answer(query: str, start: float, end: float, at: float) -> dict:
    """A query_range answer for one of QUERIES, from `start` to `end`, for the outage in progress at `at`: the
    simulator's last tick is at `at`, earlier ticks every TICK_SECONDS before it. Unknown queries match nothing,
    as an unknown metric name does in Prometheus."""
    metric = next((m for m, q in QUERIES.items() if q == query.strip()), None)
    if metric is None or end < start:
        return {"status": "success", "data": {"resultType": "matrix", "result": []}}
    inc = _incident(at)
    last = sim.WINDOW_TICKS - 1

    def value(service: str, ts: float) -> float:
        tick = last - round((at - ts) / sim.TICK_SECONDS)
        return inc.series[service][metric][min(max(tick, 0), last)]  # the edges hold their value

    first = at - round((at - start) / sim.TICK_SECONDS) * sim.TICK_SECONDS
    stamps = [first + k * sim.TICK_SECONDS for k in range(int((end - first) // sim.TICK_SECONDS) + 1)]
    result = [{"metric": {"service": s}, "values": [[ts, repr(round(value(s, ts), 6))] for ts in stamps]}
              for s in sim.SERVICES]
    return {"status": "success", "data": {"resultType": "matrix", "result": result}}


def _replicaset(service: str, version: object) -> str:
    """A ReplicaSet's name as Kubernetes makes it: the Deployment's name and a pod-template-hash."""
    return f"{service}-" + "".join(random.Random(f"sherlog-demo:{service}:{version}").choices(HASH_LETTERS, k=10))


def instant(query: str, at: float) -> dict:
    """A `query` (instant) answer for the outage in progress at `at`. A query on GRAPH_METRIC gets the shop's call
    graph, one series per call. A query on DEPLOY_METRIC gets, for each service it names in quotes (every service
    when it names none), the ReplicaSet that service has run on for days, and for the service this hour's outage is
    about a new one as well, created DEPLOY_LEAD_SECONDS before its fault began. Any other query matches nothing."""
    def vector(samples) -> dict:
        result = [{"metric": labels, "value": [at, repr(float(value))]} for labels, value in samples]
        return {"status": "success", "data": {"resultType": "vector", "result": result}}

    if GRAPH_METRIC in query:
        return vector(({"client": s, "server": c}, 1) for s, callees in sim.CALLEES.items() for c in callees)
    if DEPLOY_METRIC not in query:
        return vector(())
    inc = _incident(at)
    hour = int(at // HOUR_SECONDS)
    began = at - (sim.WINDOW_TICKS - 1 - inc.onset) * sim.TICK_SECONDS
    named = [s for s in sim.SERVICES if f'"{s}"' in query] or list(sim.SERVICES)
    created = [(s, "last-good", hour * HOUR_SECONDS - LAST_GOOD_SECONDS) for s in named]
    if inc.root in named:
        created.append((inc.root, hour, began - DEPLOY_LEAD_SECONDS))
    return vector(({"namespace": NAMESPACE, "replicaset": _replicaset(s, version)}, t) for s, version, t in created)


def fetch(url: str, at: float):
    """connect.Fetch for the demo store, answered in-process (no request to the server's own address): a query_range
    URL by `answer`, an instant query's by `instant`."""
    parts = urllib.parse.urlsplit(url)
    params = urllib.parse.parse_qs(parts.query)
    get = lambda k: params.get(k, [""])[0]  # noqa: E731
    if parts.path.endswith("/api/v1/query"):
        return instant(get("query"), at)
    return answer(get("query"), float(get("start")), float(get("end")), at)


def truth(at: float) -> dict:
    """What the demo broke for the outage at `at`: shown after an investigation, never to the agent."""
    root, fault, _ = scenario(at)
    return {"root": root, "fault": fault}
