"""Sherlog on a team's own monitoring: query a Prometheus-compatible store (Prometheus, Mimir, Thanos,
VictoriaMetrics, Grafana Cloud, ...) for the 10 minutes before an alert, and turn the answers into the same incident
document an upload is (promdoc.py, shared with scripts/prom_to_sherlog.py). Configured by environment, so no address
or secret lives in the repository:

    SHERLOG_PROM_URL     the store's base URL, e.g. https://prometheus.example.com
    SHERLOG_PROM_TOKEN   optional bearer token
    SHERLOG_PROM_CONFIG  JSON: {"queries": {"latency_ms": PromQL, "error_rate": ..., "cpu_pct": ..., "memory_mb": ...},
                         "service_label": "service", "calls": {"svc": ["services it calls"]}, "rename": {...}}

Each query returns one series per service, labelled with service_label (for example `sum by (service) (...)`).
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

import promdoc
import sim

log = logging.getLogger("sherlog")

QUERY_TIMEOUT_SECONDS = 15
MAX_ANSWER_BYTES = 5_000_000          # one query's answer; ten minutes of a few dozen series is far less
STEP_SECONDS = sim.TICK_SECONDS
WINDOW_SECONDS = sim.WINDOW_TICKS * sim.TICK_SECONDS

Fetch = Callable[[str], dict]         # a query_range (or instant query) URL -> its parsed JSON answer
DEPLOY_QUERY = "kube_replicaset_created"  # kube-state-metrics: when each ReplicaSet was made, unix seconds
DEPLOY_LOOKBACK_SECONDS = 3600            # a ReplicaSet made in the hour before the incident's end is a recent deploy
MAX_DEPLOYS = 20                          # the newest this many are kept, whatever the store sends
_REPLICASET = re.compile(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?")  # a Kubernetes name: <deployment>-<pod-template-hash>
# A team's CPU is summed over its instances and cores, so it passes 100%, and its CPU and memory are not on the
# simulator's scale. Under names of their own they get no cap and the noise floor of an upload's own metric (1% of
# the level, sim.std_floor), not the simulator's fixed one. Sherlog's demo store serves the simulator: it keeps them.
STORE_NAMES = {"latency_ms": "latency_ms", "error_rate": "error_rate", "cpu_pct": "cpu", "memory_mb": "memory"}


@dataclass(frozen=True)
class Source:
    url: str
    queries: Mapping[str, str]
    service_label: str = "service"
    calls: Mapping[str, list[str]] | None = None
    rename: Mapping[str, str] = field(default_factory=dict)
    token: str | None = None
    simulated: bool = False  # the store serves the simulator (Sherlog's demo store): read with the simulator's names


def _source(url: str, config: Mapping, token: str | None, where: str) -> Source:
    """A store from its URL and config, checked; `where` names the config in the errors."""
    queries = config.get("queries") or {}
    missing = [m for m in sim.METRICS if not isinstance(queries.get(m), str) or not queries[m].strip()]
    if missing:
        raise ValueError(f"{where} needs a PromQL query for {', '.join(missing)}")
    calls = config.get("calls")
    if calls is not None and not (isinstance(calls, Mapping) and all(
            isinstance(k, str) and isinstance(v, list) and all(isinstance(x, str) for x in v) for k, v in calls.items())):
        raise ValueError(f"{where}: calls must map each service to the list of services it calls")
    return Source(url=url, queries={m: queries[m] for m in sim.METRICS},
                  service_label=str(config.get("service_label") or "service"), calls=calls,
                  rename=dict(config.get("rename") or {}), token=token or None)


def source_from_env(env: Mapping[str, str] = os.environ) -> Source | None:
    """The team's store as configured, None when no store is configured, ValueError when the config is wrong."""
    url = env.get("SHERLOG_PROM_URL", "").strip().rstrip("/")
    if not url:
        return None
    if not url.startswith(("https://", "http://")):
        raise ValueError("SHERLOG_PROM_URL must start with https:// or http://")
    try:
        config = json.loads(env.get("SHERLOG_PROM_CONFIG") or "{}")
    except ValueError as exc:
        raise ValueError(f"SHERLOG_PROM_CONFIG is not valid JSON: {exc}") from None
    return _source(url, config, env.get("SHERLOG_PROM_TOKEN"), "SHERLOG_PROM_CONFIG")


def source_from_request(url: str, config: Mapping | None, token: str | None) -> Source:
    """A store an integration names (the Jira app's settings): https only, the config checked as the server's is."""
    url = url.strip().rstrip("/")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("the store's URL must be https://host[/path], with no user name or password in it")
    return _source(url, config or {}, token, "the store's config")


def _public(host: str) -> bool:
    """Whether every address `host` resolves to is on the public internet: no private, loopback, link-local
    (cloud metadata) or reserved address, so a named store cannot reach the server's own network."""
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    return bool(infos) and all(ipaddress.ip_address(info[4][0].split("%")[0]).is_global for info in infos)


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # a redirect could point inside; urllib then raises its 3xx
        return None


_OPENER = urllib.request.build_opener(_NoRedirects)


def query_url(source: Source, promql: str, start: float, end: float) -> str:
    params = urllib.parse.urlencode({"query": promql, "start": f"{start:.3f}", "end": f"{end:.3f}",
                                     "step": f"{STEP_SECONDS}s"})
    return f"{source.url}/api/v1/query_range?{params}"


def http_fetch(source: Source) -> Fetch:
    """GET a query_range URL with the source's token; refuses an answer too large to be ten minutes of data."""
    headers = {"Accept": "application/json", **({"Authorization": f"Bearer {source.token}"} if source.token else {})}

    def get(url: str) -> dict:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=QUERY_TIMEOUT_SECONDS) as res:
            body = res.read(MAX_ANSWER_BYTES + 1)
        if len(body) > MAX_ANSWER_BYTES:
            raise ValueError("the store's answer is too large for one 10-minute window")
        return json.loads(body)

    return get


def safe_fetch(source: Source) -> Fetch:
    """http_fetch for a store a caller named: its host must resolve to public addresses only, and redirects are
    refused. ponytail: the name is resolved again on connect, so DNS rebinding stays possible; pin the address
    in the connection if stores named by untrusted callers ever reach this (today only the partner key does)."""
    host = urllib.parse.urlsplit(source.url).hostname or ""
    headers = {"Accept": "application/json", **({"Authorization": f"Bearer {source.token}"} if source.token else {})}

    def get(url: str) -> dict:
        if urllib.parse.urlsplit(url).hostname != host or not _public(host):
            raise ValueError(f"{host} is not a public address, so Sherlog will not query it")
        try:
            with _OPENER.open(urllib.request.Request(url, headers=headers), timeout=QUERY_TIMEOUT_SECONDS) as res:
                body = res.read(MAX_ANSWER_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise ValueError(f"the store answered {exc.code}" + (" (a redirect, refused)" if 300 <= exc.code < 400
                                                                  else "")) from None
        if len(body) > MAX_ANSWER_BYTES:
            raise ValueError("the store's answer is too large for one 10-minute window")
        return json.loads(body)

    return get


def instant_url(source: Source, promql: str, at: float) -> str:
    return f"{source.url}/api/v1/query?{urllib.parse.urlencode({'query': promql, 'time': f'{at:.3f}'})}"


def read_deploys(source: Source, end: float, fetch: Fetch, services: tuple[str, ...]) -> tuple[sim.Deploy, ...]:
    """The recent deploys of these services, from kube-state-metrics: each ReplicaSet made in the hour before `end`
    whose Deployment, the name before its pod-template-hash, is one of `services`; its name is the version. Best effort:
    () when the store does not answer, or knows no such ReplicaSet (no kube-state-metrics, other names)."""
    try:
        result = fetch(instant_url(source, DEPLOY_QUERY, end))["data"]["result"]
    except Exception as exc:  # a store that cannot say what changed changes nothing else
        log.warning("no deploys read from %s: %s", source.url, exc)
        return ()
    found = {d for r in result if (d := _deploy(r, end, services))} if isinstance(result, list) else set()
    return tuple(sorted(found, key=lambda d: d.tick)[-MAX_DEPLOYS:])


def _deploy(series: object, end: float, services: tuple[str, ...]) -> sim.Deploy | None:
    """One series of the answer as a recent deploy of one of `services`, or None."""
    try:
        name, made = series["metric"]["replicaset"], float(series["value"][1])
    except (KeyError, TypeError, ValueError, IndexError):
        return None
    if not isinstance(name, str) or not _REPLICASET.fullmatch(name) or not end - DEPLOY_LOOKBACK_SECONDS <= made <= end:
        return None
    service = name.rsplit("-", 1)[0]
    if service not in services:
        return None
    return sim.Deploy(service, name, sim.WINDOW_TICKS - 1 - round((end - made) / sim.TICK_SECONDS))


def fetch_document(source: Source, end: float, fetch: Fetch | None = None) -> dict:
    """The incident document for the 10 minutes ending at `end` (unix seconds), checked as an upload is."""
    get = fetch or http_fetch(source)
    services = tuple(source.calls) if source.calls else None
    name = (lambda m: m) if source.simulated else STORE_NAMES.__getitem__
    start = end - WINDOW_SECONDS
    series: dict = {}
    for metric in sim.METRICS:
        # a step of margin on each side, so resampling has a sample at both edges of the window
        answer = get(query_url(source, source.queries[metric], start - STEP_SECONDS, end + STEP_SECONDS))
        loaded = promdoc.load_matrix(answer, metric, source.service_label, dict(source.rename), services)
        series = {**series, **{(s, name(m)): points for (s, m), points in loaded.items()}}
    return promdoc.convert(series, end, dict(source.calls) if source.calls else _graph_for({s for s, _ in series}),
                           tuple(map(name, sim.METRICS)))


def _graph_for(found: set[str]) -> dict[str, list[str]] | None:
    """With no call graph given: the shop's when the store holds exactly the shop's services (the demo store, the
    OpenTelemetry demo), else each service found, calling nothing. Then Sherlog still finds the service that is
    abnormal, but cannot tell a cause from a service it slowed down; a team gives `calls` for that."""
    return None if found == set(sim.SERVICES) else {s: [] for s in sorted(found)}
