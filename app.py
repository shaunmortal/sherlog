"""Sherlog web app: break a service in the simulated shop and watch the agent investigate.

    uv run --env-file .env uvicorn app:app --reload
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import secrets
import html
import urllib.parse
import json
import logging
import os
import random
import re
import subprocess
import threading
import time
from collections import deque
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterator, Literal

import anthropic
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

import alerts
import bench
import byo
import changes
import chaoslab
import connect
import demoprom
import fixcheck
import guide
import moriarty
import history
import impact
import investigate
import mcp_investigation as inquiry
import mcp_server
import notify
import reference
import shield
import sim
from testbed import chaos as chaos_script
from testbed.system import GRAPH as REAL_CALLS
from testbed.system import SERVICES as REAL_SERVICES

STATIC = Path(__file__).parent / "static"
LIVE_RUNS_PER_IP_PER_HOUR = 6
LIVE_RUNS_PER_DAY = 200
# a trusted integration's workspace (a Jira site: a team, or a judge trying every feature) gets more, from a pool of
# its own, so visitors of the public site can never use up what the integrations need
LIVE_RUNS_PER_SITE_PER_HOUR = 20
LIVE_RUNS_PER_DAY_FOR_SITES = 600
HOUR_SECONDS = 3600
HEALTHY_SEED = 7
# a model call that runs longer than this is stuck (recorded calls wrote at most about 1,600 output tokens): fail it,
# so the stream ends with an error event instead of waiting out the SDK's 10-minute default, three times over
LIVE_CALL_TIMEOUT_SECONDS = 120
LIVE_CALL_RETRIES = 1
STREAM_FAILED = "The investigation hit an unexpected error. Try again, or watch a recorded outage."
SHORT_SHA = 7
# a 422's detail names only the first few problems: one wrong field in every log line of an upload is thousands
# of errors, too many for the console's alert line to read out; `errors` still lists every one for a script
SHOWN_PROBLEMS = 3
SHOWN_KEY_CHARS = 80  # a 422 echoes at most this much of any one key in an error location
SHOWN_MSG_CHARS = 500  # and of any one message (long enough for the list of allowed names)


def _git_version() -> str:
    """The checked-out commit, read once at start-up. Deploys carry no .git, so they report their sha from the env."""
    try:
        done = subprocess.run(["git", "rev-parse", f"--short={SHORT_SHA}", "HEAD"], cwd=STATIC.parent,
                              capture_output=True, text=True, timeout=2, check=True)
    except (OSError, subprocess.SubprocessError):
        return "dev"
    return done.stdout.strip() or "dev"


GIT_VERSION = _git_version()


def _version() -> str:
    """The deployed commit's short sha, else the checked-out one."""
    return os.environ.get("VERCEL_GIT_COMMIT_SHA", "")[:SHORT_SHA] or GIT_VERSION


log = logging.getLogger("sherlog")
# Swagger UI is served by a route below, so the policy can hash its inline script; nothing links ReDoc, so it is off
app = FastAPI(title="Sherlog API", version=_version(), docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

# --- headers on every response: a content security policy and the usual hardening ----------------------------------
# Scripts and stylesheets load only from this server, the font host and two folders on the CDN: one exact version of
# three.js (the story page's 3D shop) and of Swagger UI (/docs), each file pinned in the page with its integrity
# hash. Each page's inline <script>, import map and <style> is allowed by its hash, read from the page at start-up,
# so editing a page cannot leave its own code blocked. No 'unsafe-inline' anywhere: the pages set their dynamic
# styles through the DOM, never through style="" attributes.
THREE = "https://cdn.jsdelivr.net/npm/three@0.160.0/"
SWAGGER_UI = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.34.1/"
FONT_CSS, FONT_FILES = "https://fonts.googleapis.com", "https://fonts.gstatic.com"
PAGES = ("landing.html", "index.html", "status.html", "reference.html", "404.html", "guide.html", "swagger.html")
INLINE_CODE = re.compile(r'<(script|style)(?: type="importmap")?>(.*?)</\1>', re.S)


def _inline_hashes(pages: list[str]) -> dict[str, str]:
    """The sha256 source of every inline script and style block on these pages, by tag."""
    found: dict[str, set] = {"script": set(), "style": set()}
    for page in pages:
        for tag, code in INLINE_CODE.findall(page):
            found[tag].add(f"'sha256-{base64.b64encode(hashlib.sha256(code.encode()).digest()).decode()}'")
    return {tag: " ".join(sorted(hashes)) for tag, hashes in found.items()}


_HASHES = _inline_hashes([(STATIC / name).read_text(encoding="utf-8") for name in PAGES])
CSP = "; ".join([
    "default-src 'self'",
    f"script-src 'self' {THREE} {SWAGGER_UI} {_HASHES['script']}",
    f"style-src 'self' {FONT_CSS} {SWAGGER_UI} {_HASHES['style']}",
    f"font-src {FONT_FILES}",
    "img-src 'self' data:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])
SECURITY_HEADERS = [(name.encode(), value.encode()) for name, value in {
    "content-security-policy": CSP,
    "x-content-type-options": "nosniff",
    "referrer-policy": "strict-origin-when-cross-origin",
    "x-frame-options": "DENY",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
    "cross-origin-opener-policy": "same-origin",
}.items()]


# Pages, docs and static files change only with a deploy, which starts the CDN's cache afresh, so the CDN may keep
# them 5 minutes and serve a stale copy while it refetches. Browsers still revalidate (max-age=0). Never the API or
# MCP, whose answers change with live runs.
PAGE_CACHE = (b"cache-control", b"public, max-age=0, s-maxage=300, stale-while-revalidate=86400")


def cacheable(scope: dict, status: int, headers: list) -> bool:
    """A successful GET or HEAD of a page or static file that did not set its own Cache-Control."""
    path = scope["path"]
    return (scope["method"] in ("GET", "HEAD") and status == 200
            and not (path in ("/api", "/mcp") or path.startswith(("/api/", "/mcp/")))
            and all(name.lower() != b"cache-control" for name, _ in headers))


class SecurityHeaders:
    """Adds SECURITY_HEADERS to every HTTP response, streamed ones too (plain ASGI, so nothing is buffered), and
    PAGE_CACHE to the cacheable ones."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = message.get("headers", [])
                cache = [PAGE_CACHE] if cacheable(scope, message["status"], headers) else []
                message = {**message, "headers": [*headers, *SECURITY_HEADERS, *cache]}
            await send(message)

        await self.inner(scope, receive, send_with_headers)


app.add_middleware(SecurityHeaders)

# ponytail: in-memory limits are per server instance; move to Redis if the app runs on many instances.
_lock = threading.Lock()
_runs_by_ip: dict[str, deque] = {}
_runs_today = {"day": "", "count": 0}


class BreakRequest(BaseModel):
    service: Literal[sim.SERVICES]
    fault: Literal[tuple(sim.FAULTS)]
    model: Literal[(*investigate.MODELS, investigate.AUTO)] = "opus"
    hard: bool = False


def _live_enabled() -> bool:
    """A key is set, and the owner has not switched live runs off (SHERLOG_LIVE=off, then redeploy)."""
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    return has_key and os.environ.get("SHERLOG_LIVE", "on").strip().lower() != "off"


def _model_refusal(model: str) -> str | None:
    """Why this model may not run live now, or None. SHERLOG_LIVE_MODELS (e.g. "auto, haiku") limits the choice."""
    allowed = [m.strip() for m in os.environ.get("SHERLOG_LIVE_MODELS", "").split(",") if m.strip()]
    if not allowed or model in allowed:
        return None
    return f"Live runs with {model} are paused; pick {', '.join(allowed)}, or watch a recorded outage."


MAX_SITE_CHARS = 120


def _partner_site(request: Request) -> str | None:
    """The workspace a trusted integration speaks for (the Jira app sends its site), or None. Integrations call from
    shared cloud addresses, so without this every one of their users would share one address's limits. Trusted only
    with SHERLOG_PARTNER_KEY, which the integration keeps server-side."""
    key = os.environ.get("SHERLOG_PARTNER_KEY", "")
    given = request.headers.get("x-sherlog-key", "")
    site = request.headers.get("x-sherlog-site", "").strip()[:MAX_SITE_CHARS]
    if not key or not site or not hmac.compare_digest(given.encode(), key.encode()):
        return None
    return site


def _client_ip(request: Request) -> str:
    """Who the live-run limits count: a trusted integration's workspace, else the visitor's address."""
    if site := _partner_site(request):
        return f"site:{site}"
    # ponytail: Vercel sets x-real-ip to the visitor's address itself; a client-sent x-forwarded-for could
    # be forged to dodge the per-visitor limit. Behind another proxy, configure uvicorn --proxy-headers.
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown")


LIVE_DAY_TTL = 2 * 24 * 3600


def _limits(ip: str) -> tuple[int, int, str]:
    """(runs per hour, runs per day, the daily pool's name) for a visitor, or for a trusted integration's site."""
    if ip.startswith("site:"):
        return LIVE_RUNS_PER_SITE_PER_HOUR, LIVE_RUNS_PER_DAY_FOR_SITES, "sites"
    return LIVE_RUNS_PER_IP_PER_HOUR, LIVE_RUNS_PER_DAY, "public"


def _take_shared_live_slot(ip: str, now: float) -> str | None:
    """The same limits, counted in Redis so every server instance shares them (the IP is hashed, never stored)."""
    per_hour, per_day, pool = _limits(ip)
    visitor = hashlib.sha256(ip.encode()).hexdigest()[:16]
    hour_key = f"sherlog:live-ip:{visitor}:{int(now // HOUR_SECONDS)}"
    mine = notify.redis(["INCR", hour_key])
    if mine == 1:
        notify.redis(["EXPIRE", hour_key, HOUR_SECONDS])
    if mine > per_hour:
        return "You have used your live runs for this hour. Try a recorded outage meanwhile."
    day_key = f"sherlog:live-day:{pool}:{time.strftime('%Y-%m-%d', time.gmtime(now))}"
    count = notify.redis(["INCR", day_key])
    if count == 1:
        notify.redis(["EXPIRE", day_key, LIVE_DAY_TTL])
    if count > per_day:
        return "Today's live runs are used up. Try a recorded outage meanwhile."
    return None


def _take_live_slot(ip: str) -> str | None:
    """Reserve one live run for this IP, or say why not. Live runs cost API credits. Shared across instances
    through Redis when it is configured; per instance otherwise, or if Redis fails."""
    if notify.redis_configured():
        try:
            return _take_shared_live_slot(ip, time.time())
        except Exception:
            log.exception("shared live-run limit unavailable; using this instance's")
    now = time.time()
    today = time.strftime("%Y-%m-%d", time.gmtime(now))
    with _lock:
        if _runs_today["day"] != today:
            _runs_today.update(day=today, count=0, sites=0)
            _runs_by_ip.clear()  # keeps the table to at most a day's worth of visitors
        recent = _runs_by_ip.get(ip, deque())
        while recent and now - recent[0] > HOUR_SECONDS:
            recent.popleft()
        per_hour, per_day, pool = _limits(ip)
        if len(recent) >= per_hour:
            return "You have used your live runs for this hour. Try a recorded outage meanwhile."
        if _runs_today.get(pool, 0) >= per_day if pool == "sites" else _runs_today["count"] >= per_day:
            return "Today's live runs are used up. Try a recorded outage meanwhile."
        recent.append(now)
        _runs_by_ip[ip] = recent  # only visitors who actually got a run are tracked
        if pool == "sites":
            _runs_today[pool] = _runs_today.get(pool, 0) + 1
        else:
            _runs_today["count"] += 1
    return None


REPLAY_VARIANTS = ("agent", "hard-agent")  # the Opus agent's recorded runs, normal then hard mode
# then the cheaper models' hard-mode runs that answered wrong and that the rollback replay caught, so a visitor
# can watch the check fail an answer, not only pass one
CAUGHT_VARIANTS = ("hard-haiku", "hard-sonnet")


def _replays() -> list[dict]:
    paths = [bench.runs_path(v) for v in (*REPLAY_VARIANTS, *CAUGHT_VARIANTS)]
    return _load_replays(tuple(p.stat().st_mtime if p.exists() else 0.0 for p in paths))


def _caught(record: dict) -> bool:
    """The answer went out, named the wrong service, and rolling it back did not end the outage."""
    answer = record["truth"]["ai_answer"]
    return bool(answer) and answer != record["root"] and not bench.rollback_proves(
        record["root"], record["fault"], record["seed"], record.get("hard", False), answer)


@lru_cache(maxsize=1)
def _load_replays(mtimes: tuple) -> list[dict]:
    """Each recorded run with whether it is a caught wrong answer. The caught ones come after every Opus run, so
    adding them renumbers nothing."""
    opus = [{"record": r, "caught": False} for v in REPLAY_VARIANTS for r in bench.load(bench.runs_path(v))]
    caught = [{"record": r, "caught": True} for v in CAUGHT_VARIANTS for r in bench.load(bench.runs_path(v))
              if _caught(r)]
    return [*opus, *caught]


def _live_runs_today() -> int:
    today = time.strftime("%Y-%m-%d", time.gmtime())
    with _lock:
        return _runs_today["count"] if _runs_today["day"] == today else 0


def _sse(events: Iterator[dict]) -> Iterator[str]:
    try:
        for event in events:
            yield f"data: {json.dumps(event)}\n\n"
    except Exception:
        # investigate() already turns API errors into events; this catches the rest, so the console gets a
        # reason instead of a stream that just stops
        log.exception("live stream failed")
        yield f"data: {json.dumps({'type': 'error', 'message': STREAM_FAILED})}\n\n"


def _enrich(events: Iterator[dict], inc: sim.Incident,
            read_deploys: Callable[[], tuple[sim.Deploy, ...]] | None = None, who_feels: bool = True) -> Iterator[dict]:
    """Add what the console shows but the agent never sees: the telemetry after the agent's cut-off (so the
    charts keep running while it investigates), the blast-radius and rollback checks of its answer, and after the
    verdict, who feels it (impact.py, unless `who_feels` is off) and what changed: the recent deploys, the incident's
    own or `read_deploys()`'s, each judged (changes.py)."""
    rest = {s: {m: inc.series[s][m][inc.now + 1:] for m in inc.measured[s]} for s in inc.services}
    for event in events:
        if event["type"] == "telemetry":
            yield {**event, "rest": rest}
        elif event["type"] == "verdict":
            checked = {"update_flags": investigate.update_flags(event.get("customer_update"), inc.services)}
            if event.get("answer"):
                # only a simulated outage can be replayed with the answer rolled back; uploaded telemetry has no seed
                rollback = {"rollback": investigate.rollback_check(inc, event["answer"])} if inc.root else {}
                checked = {**checked, "blast": investigate.blast_radius(inc, event["answer"]), **rollback,
                           "why_not": investigate.why_not(inc, event["answer"], event.get("causes") or [])}
            yield {**event, **checked}
            yield from _who_feels_it(inc, event) if who_feels else ()
            yield from _what_changed(inc, event, read_deploys)
        else:
            yield event


def _who_feels_it(inc: sim.Incident, verdict: dict) -> list[dict]:
    """The "impact" event after the verdict, when the services customers use report their latency or errors. It only
    adds to the stream: if it fails, that is logged and the stream goes on as it was."""
    try:
        found = impact.event(inc, verdict)
        return [found] if found else []
    except Exception:
        log.exception("the who-feels-it check failed")
        return []


def _what_changed(inc: sim.Incident, verdict: dict,
                  read_deploys: Callable[[], tuple[sim.Deploy, ...]] | None) -> list[dict]:
    """The "changes" event after the verdict, when there were deploys. It only adds to the stream: if it fails, that is
    logged and the stream goes on as it was."""
    try:
        deploys = read_deploys() if read_deploys else inc.deploys
        return [changes.event(inc, deploys, verdict)] if deploys and inc.alarm is not None else []
    except Exception:
        log.exception("the what-changed check failed")
        return []


def _live_client() -> anthropic.Anthropic:
    return anthropic.Anthropic(timeout=LIVE_CALL_TIMEOUT_SECONDS, max_retries=LIVE_CALL_RETRIES)


def _evidence() -> dict:
    """Benchmark tables for the Evidence view, precomputed in runs/evidence.json by bench.py."""
    paths = [bench.EVIDENCE, *(bench.runs_path(v) for v in bench.VARIANTS)]
    return _load_evidence(tuple(p.stat().st_mtime if p.exists() else 0.0 for p in paths))


@lru_cache(maxsize=1)
def _agent_benchmark(mtime: float) -> dict:
    """The Opus agent's summary for /api/meta, read once per version of its 4 MB run file, not per page load."""
    return bench.summarize(bench.load(bench.runs_path("agent")))


@lru_cache(maxsize=1)
def _load_evidence(mtimes: tuple) -> dict:
    return bench.evidence_cached()


REAL_RESULTS = STATIC.parent / "runs" / "real-benchmark" / "results.json"
REAL_METHODS = ("auto", "graph", "mmnsigma", "nsigma", "baro")  # the README's real-benchmark table, in its order
REAL_PAIRED = ("graph", "mmnsigma", "nsigma")  # the auto route against each, case by case
REAL_AGENT = ("cases", "answered", "handed_to_human", "wrong_when_answered", "handed_to_opus", "cost_usd_total",
              "cost_usd_median")


@lru_cache(maxsize=1)
def _real_benchmark() -> dict:
    """The test set of the public benchmark of benchmark outages, from runs/real-benchmark/results.json, which
    scripts/benchmark/report.py recomputes from the run records with no API calls (docs/real-benchmark.md)."""
    res = json.loads(REAL_RESULTS.read_text())
    scores = ("AC@1", "AC@1_ci95", "AC@3", "Avg@5")
    return {
        "source": "runs/real-benchmark/results.json, recomputed by `python scripts/benchmark/report.py` with no API "
                  "calls; the method and every table: docs/real-benchmark.md. Data: RCAEval benchmark, MIT licence.",
        "cases": res["split"]["test"],
        "systems": "three real microservice systems (12, 15 and 68 services), each fault injected on purpose",
        "system_count": sum(k.startswith("system ") for k in res["methods"]["auto"]),
        "methods": {k: {"label": res["methods"][k]["label"], **{s: res["methods"][k]["all"][s] for s in scores}}
                    for k in REAL_METHODS},
        "auto_vs": {k: res["paired"]["auto"][k] for k in REAL_PAIRED},
        "most_abnormal_first": res["methods"]["zscore"]["all"]["AC@1"],  # the z-score ranking's first pick
        "agent": {k: res["methods"]["auto"]["sherlog"][k] for k in REAL_AGENT},
    }


@lru_cache(maxsize=1)
def _healthy_series() -> dict:
    """A fault-free shop, looped by the console while nothing is broken."""
    return sim.simulate(None, None, seed=HEALTHY_SEED).series


def _clip(part, limit: int):
    """A key or message as a 422 shows it: a huge key in an upload must not come back in full."""
    if not isinstance(part, str) or len(part) <= limit:
        return part
    return part[:limit - 1] + "…"


def _bad_input(errors: list[dict]) -> dict:
    """One sentence the console can show, plus each error's location for an uploader's script. The sentence's paths
    skip the leading body/path/query (or arguments, for an MCP tool), so a nested field reads series.cart.cpu_pct.3.
    Every echoed key and message is clipped, so a huge key in an upload does not come back in full."""
    errors = [{"loc": [_clip(part, SHOWN_KEY_CHARS) for part in e["loc"]], "msg": _clip(e["msg"], SHOWN_MSG_CHARS)}
              for e in errors]
    problems = "; ".join(f"{'.'.join(map(str, e['loc'][1:])) or e['loc'][0]}: {e['msg']}"
                         for e in errors[:SHOWN_PROBLEMS])
    more = f"; and {len(errors) - SHOWN_PROBLEMS} more." if len(errors) > SHOWN_PROBLEMS else ""
    return {"detail": f"Bad input. {problems}{more}", "errors": errors}


@app.exception_handler(RequestValidationError)
def bad_input(request: Request, exc: RequestValidationError) -> JSONResponse:
    """422 with the problems in one sentence and every error listed."""
    return JSONResponse(_bad_input([{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]), status_code=422)


def _wants_page(request: Request) -> bool:
    """A browser asking for a page: it accepts HTML and the path is not the API's or the MCP endpoint's."""
    path = request.url.path
    api = path in ("/api", "/mcp") or path.startswith("/api/")
    return not api and "text/html" in request.headers.get("accept", "")


@app.exception_handler(StarletteHTTPException)
async def not_found(request: Request, exc: StarletteHTTPException) -> Response:
    """A browser that follows a dead link gets the site's 404 page; scripts and API clients get JSON as before."""
    if exc.status_code == 404 and _wants_page(request):
        return FileResponse(STATIC / "404.html", status_code=404)
    return await http_exception_handler(request, exc)


# every page and the health check also answer HEAD: uptime monitors send it, and a GET-only route answers 405.
# HEAD stays out of /docs, where it would only repeat the GET.
@app.get("/")
@app.head("/", include_in_schema=False)
def story() -> FileResponse:
    """The story page: what Sherlog does, told with a recorded outage and the benchmark."""
    return FileResponse(STATIC / "landing.html")


@app.get("/console")
@app.head("/console", include_in_schema=False)
def console() -> FileResponse:
    """The console: break a service, replay a recorded outage, read the evidence or upload your own."""
    return FileResponse(STATIC / "index.html")


@app.get("/status")
@app.head("/status", include_in_schema=False)
def status() -> FileResponse:
    """The status page: live mode, replays, today's live runs and the deployed version."""
    return FileResponse(STATIC / "status.html")


@app.get("/llms.txt")
@app.head("/llms.txt", include_in_schema=False)
def llms_txt() -> FileResponse:
    """A map of Sherlog for AI tools, in plain text: the pages, the API, the MCP endpoint and its tools, the upload
    format and the docs."""
    return FileResponse(STATIC / "llms.txt", media_type="text/plain; charset=utf-8")


@app.get("/reference", include_in_schema=False)
@app.head("/reference", include_in_schema=False)
def api_reference() -> HTMLResponse:
    """The API reference the footers link to: every route in the OpenAPI schema, in the site's accessible style."""
    return HTMLResponse(reference.render(app.openapi(), (STATIC / "reference.html").read_text(encoding="utf-8")))


@app.get("/docs", include_in_schema=False)
def swagger_ui() -> FileResponse:
    """Swagger UI, for developers who want to try each route: our own page around it, so it passes WCAG 2.2 AA."""
    return FileResponse(STATIC / "swagger.html")


# the docs, rendered from the repository's markdown once, at start-up (guide.py)
GUIDE = guide.build((STATIC / "guide.html").read_text(encoding="utf-8"))


@app.get("/guide")
@app.head("/guide", include_in_schema=False)
def guide_index() -> HTMLResponse:
    """The docs: how Sherlog works, the benchmarks on benchmark outages and a real running system, the MCP connector,
    the upload format, open-weights models and reproducibility."""
    return HTMLResponse(GUIDE[""])


@app.get("/guide/{page}")
@app.head("/guide/{page}", include_in_schema=False)
def guide_page(page: str) -> HTMLResponse:
    """One page of the docs, rendered from the repository's markdown, such as `/guide/mcp`."""
    if page not in GUIDE:  # "" is the index, and a path segment is never empty
        raise HTTPException(404, "No docs page with that name.")
    return HTMLResponse(GUIDE[page])


# what crawlers and security researchers look for at the site's root
SITE_FILES = {"/robots.txt": ("robots.txt", "text/plain; charset=utf-8"),
              "/sitemap.xml": ("sitemap.xml", "application/xml"),
              "/.well-known/security.txt": ("security.txt", "text/plain; charset=utf-8")}


def _site_file(name: str, media: str) -> Callable[[], FileResponse]:
    # a closure with no parameters: a lambda's default arguments would become query parameters a visitor could set
    def serve() -> FileResponse:
        return FileResponse(STATIC / name, media_type=media)
    return serve


for _path, (_name, _media) in SITE_FILES.items():
    app.add_api_route(_path, _site_file(_name, _media), methods=["GET", "HEAD"], include_in_schema=False)


@app.get("/api/health")
@app.head("/api/health", include_in_schema=False)
def health() -> dict:
    """What the status page shows. Local and fast: no API calls, no secrets."""
    recorded = len(_replays())
    return {
        "ok": recorded > 0,
        "live": _live_enabled(),
        "models": [*investigate.MODELS, investigate.AUTO],
        "recorded_outages": recorded,
        "live_runs_today": _live_runs_today(),
        "live_runs_per_day": LIVE_RUNS_PER_DAY,
        "live_runs_per_visitor_per_hour": LIVE_RUNS_PER_IP_PER_HOUR,
        "live_runs_per_site_per_hour": LIVE_RUNS_PER_SITE_PER_HOUR,
        "server_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "version": _version(),
    }


@app.get("/api/meta")
def meta() -> dict:
    """The shop's services, call graph, faults and metrics, the models, the benchmark tables (the shop's and the real
    outages') and a healthy loop."""
    return {
        "services": sim.SERVICES,
        "calls": sim.CALLS,
        "faults": sim.FAULTS,
        "metrics": sim.METRICS,
        "live": _live_enabled(),
        "real": {"enabled": _chaos_enabled(), "services": REAL_SERVICES, "calls": REAL_CALLS},
        "model": investigate.MODEL,
        "models": investigate.MODELS,
        "benchmark": _agent_benchmark(bench.runs_path("agent").stat().st_mtime),
        "evidence": _evidence(),
        "real_benchmark": _real_benchmark(),
        "baseline_ticks": sim.BASELINE_TICKS,
        "std_floor": sim.STD_FLOOR,
        "healthy": _healthy_series(),
    }


@app.post("/api/break")
def break_service(body: BreakRequest, request: Request) -> StreamingResponse:
    """Break a service in a freshly simulated shop and stream the investigation as server-sent events."""
    if not _live_enabled():
        raise HTTPException(503, "Live mode is off on this server. Try a recorded outage.")
    if paused := _model_refusal(body.model):
        raise HTTPException(403, paused)
    refusal = _take_live_slot(_client_ip(request))
    if refusal:
        raise HTTPException(429, refusal)
    incident = sim.simulate(body.service, body.fault, seed=random.randrange(1_000_000), hard=body.hard)
    events = investigate.incident_events(incident, client=_live_client(),
                                         model=investigate.MODELS.get(body.model, investigate.AUTO))
    return StreamingResponse(
        _sse(_enrich(events, incident)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/replays")
def replays() -> list[dict]:
    """The recorded outages that replay for free: the Opus agent's runs, then the wrong answers the rollback caught."""
    # numbered, not named: a name like "cache-latency-1040" would give away the culprit. The earliest runs predate
    # the model field; they ran on the default, Opus, as bench.summarize assumes too
    return [{"id": number, "hard": bool(r["record"].get("hard")), "caught": r["caught"],
             "model": r["record"].get("model", bench.OPUS)} for number, r in enumerate(_replays(), 1)]


@app.get("/api/replays/{number}")
def replay(number: int) -> list[dict]:
    """One recorded outage's events, as a live run streams them, with its answer's blast radius and rollback."""
    records = _replays()
    if not 1 <= number <= len(records):
        raise HTTPException(404, "No recorded outage with that number.")
    record = records[number - 1]["record"]
    # outages are deterministic from their seed, so the ticks after the cut-off can be re-simulated
    incident = sim.simulate(record["root"], record["fault"], record["seed"], record.get("hard", False))
    return list(_enrich(iter(record["events"]), incident))


# --- bring your own outage: real telemetry, with its own call graph or the shop's, see docs/bring-your-own.md -

MAX_BODY_MB = 2  # a full incident with every allowed log line fits well inside this


class InvestigateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    incident: byo.IncidentDoc
    model: Literal[(*investigate.MODELS, investigate.AUTO)] = "opus"


async def _read_body(request: Request) -> bytes:
    """The body, refused with 413 as soon as it passes the cap (never holding more than that)."""
    too_big = HTTPException(413, f"The request body is over {MAX_BODY_MB} MB.")
    cap = MAX_BODY_MB * 1_000_000
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > cap:
        raise too_big
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > cap:
            raise too_big
    return bytes(body)


async def _read_capped(request: Request, schema: type[BaseModel]) -> BaseModel:
    """Read the body under the cap and validate it with the same 422 answer FastAPI gives everywhere else."""
    body = await _read_body(request)
    try:
        return schema.model_validate_json(body)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_context=False, include_input=False)
        raise RequestValidationError([{**e, "loc": ("body", *e["loc"])} for e in errors]) from None


@lru_cache(maxsize=2)
def _sample_incident(graph: str) -> dict:
    return byo.graph_sample() if graph == "custom" else byo.sample()


@app.get("/api/sample-incident")
def sample_incident(graph: Literal["shop", "custom"] = "shop") -> dict:
    """One simulated outage in the bring-your-own format, culprit removed: download it, edit it, send it back.
    `graph=custom` gives six of its services renamed, with their own call graph in `calls`."""
    return _sample_incident(graph)


@app.post("/api/triage")
async def triage(request: Request) -> dict:
    """The no-AI checks on uploaded telemetry. No key and no live run needed, so no limit beyond the size cap."""
    return byo.triage(byo.to_incident(await _read_capped(request, byo.IncidentDoc)))


SHIELD_LINE_CHARS = 2000  # a long log line; an uploaded one is capped at byo.MAX_LOG_CHARS


class ShieldCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line: str = Field(min_length=1, max_length=SHIELD_LINE_CHARS)


@app.post("/api/shield/check")
async def shield_check(request: Request) -> dict:
    """What Sherlog does with one log line, as with every line it reads (byo._log_line): whether the shield removes
    it and why, each reading of it the shield checked (encodings, look-alike letters and leetspeak undone), and what
    the investigator gets instead. Plain code with no AI, so no limit beyond the size cap."""
    text = shield.plain((await _read_capped(request, ShieldCheck)).line)
    why = shield.reason(text)
    readings = list(dict.fromkeys(shield.views(text)[1].split(" ¦ ")))  # views joins its readings with " ¦ "
    return {"removed": why is not None, "reason": why, "readings": readings,
            "investigator_sees": shield.MARK if why else text}


@app.post("/api/investigate")
async def investigate_upload(request: Request) -> StreamingResponse:
    """The agent on uploaded telemetry: the same events as /api/break, minus the truth nobody knows."""
    if not _live_enabled():
        raise HTTPException(503, "Live mode is off on this server. POST the incident to /api/triage for the no-AI checks.")
    body = await _read_capped(request, InvestigateRequest)
    incident = byo.to_incident(body.incident)
    if incident.alarm is None:  # refused before it costs the visitor a live run
        raise HTTPException(422, "No alarm fired in this telemetry, so there is nothing to investigate.")
    if paused := _model_refusal(body.model):
        raise HTTPException(403, paused)
    refusal = _take_live_slot(_client_ip(request))
    if refusal:
        raise HTTPException(429, refusal)
    events = investigate.incident_events(incident, client=_live_client(),
                                         model=investigate.MODELS.get(body.model, investigate.AUTO))
    untold = (e for e in events if e["type"] != "truth")  # an uploaded outage has no known culprit to reveal
    return StreamingResponse(
        _sse(_enrich(untold, incident)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


SLACK_TEST_SECONDS = 3600  # one test message an hour, across every server instance
SLACK_TEST_MESSAGE = {
    "text": "Sherlog is connected to this channel.",
    "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": (
        "*Sherlog is connected* :mag:\nWhen an alert fires, the verified root cause, the evidence behind it and a "
        "draft customer update will arrive here.")}}],
}


@app.post("/api/slack/test")
def slack_test() -> dict:
    """Send one "connected" message to the team's Slack channel, at most once an hour across every instance."""
    if not notify.slack_configured():
        raise HTTPException(503, "No Slack webhook is configured on this server.")
    if not notify.redis_configured():
        raise HTTPException(503, "Shared state (Redis) is not configured on this server, so the test is off.")
    if not notify.once("slack-test", SLACK_TEST_SECONDS):
        raise HTTPException(429, "A test message was already sent in the last hour.")
    try:
        notify.post_slack(SLACK_TEST_MESSAGE)
    except Exception:
        log.exception("slack test message failed")
        raise HTTPException(502, "Slack did not accept the message. Check the webhook in the Slack app's settings.")
    return {"sent": True}


# --- alerts in, verified verdicts out: the team's own Prometheus and Slack (alerts.py, connect.py, notify.py) -----

ALERT_DEDUPE_SECONDS = 1800  # one investigation per outage group in half an hour, however often the alert repeats
ALERT_RUNS_PER_DAY = int(os.environ.get("SHERLOG_ALERT_RUNS_PER_DAY", "50"))  # across every instance (Redis)
ALERT_RUNS_TTL = 2 * 24 * 3600


def _in_background(work: Callable[[], None]) -> None:
    """Run `work` after the response is sent: kept alive with wait_until on Vercel, a thread anywhere else."""
    if os.environ.get("VERCEL"):
        from vercel.functions import wait_until
        wait_until(asyncio.to_thread(work))
    else:
        threading.Thread(target=work, daemon=True).start()


def _alert_run_allowed() -> bool:
    day = time.strftime("%Y%m%d", time.gmtime())
    count = notify.redis(["INCR", f"sherlog:alert-runs:{day}"])
    if count == 1:
        notify.redis(["EXPIRE", f"sherlog:alert-runs:{day}", ALERT_RUNS_TTL])
    return count <= ALERT_RUNS_PER_DAY


def _investigate_outage(outage: alerts.Outage, source: connect.Source, site: str, end: float) -> None:
    """Fetch the 10 minutes before `end`, investigate, and report to Slack, whatever happens on the way."""
    verdict, note = None, None
    try:
        inc = byo.to_incident(byo.IncidentDoc.model_validate(connect.fetch_document(source, end)))
        if inc.alarm is None:
            note = "Its own alarm saw nothing abnormal in the 10 minutes before the alert."
        else:
            events = _enrich(investigate.incident_events(inc, client=_live_client(), model=investigate.AUTO), inc)
            verdict = next((e for e in events if e["type"] == "verdict"), None)
            note = None if verdict else "The investigation ended without a verdict."
            verdict = _with_impact_and_changes(inc, verdict, source, end) if verdict else None
    except Exception:
        log.exception("alert investigation failed: %s", outage.key)
        note = "Reading the telemetry or the investigation failed; the server log has the details."
    link = None
    if history.configured():
        incident_id = f"{outage.key[:12]}-{int(end)}"
        try:
            conn = history.connect()
            history.save(conn, incident_id, "alert", ", ".join(outage.names), verdict, time.time())
            link = f"{site}/incidents/{incident_id}?t={history.token(incident_id, _lab_secret())}"
        except Exception:
            log.exception("could not keep incident %s", incident_id)
    try:
        notify.post_slack(alerts.slack_message(outage, verdict, site, note, link))
    except Exception:
        log.exception("slack report failed: %s", outage.key)


def _with_impact_and_changes(inc: sim.Incident, verdict: dict, source: connect.Source, end: float) -> dict:
    """The verdict, who feels it (impact.py) under "impact", and what changed: the team's recent deploys, read from its
    store after the verdict and judged (changes.py), under "changes". Each is left out when there is nothing to say
    or its check fails (logged)."""
    felt = _who_feels_it(inc, verdict)
    found = _what_changed(inc, verdict,
                          lambda: connect.read_deploys(source, end, connect.http_fetch(source), inc.services))
    return {**verdict, **({"impact": felt[0]} if felt else {}), **({"changes": found[0]["deploys"]} if found else {})}


def _changes_list(rows: list[dict]) -> str:
    """What changed, on the incident page: each recent deploy, newest first, and what the evidence says of it."""
    esc = html.escape
    items = "".join(f"<li><b>{esc(r['service'])} {esc(r['version'])}</b>: "
                    f"{esc(changes.STATUS_WORDS.get(r['status'], r['status']))}, "
                    f"{esc(changes.when(r['minutes_before_alarm']))}. {esc(r['reason'])}</li>" for r in rows)
    return f"<h2>What changed</h2><ul>{items}</ul>" if items else ""


def _incident_page(record: dict, given: str, saved: bool) -> str:
    """One kept verdict, and the two buttons that tell Sherlog whether it was right. No script: a plain form."""
    v, esc = record["verdict"], html.escape
    answer = v.get("answer")
    head = (f"Root cause: <b>{esc(answer)}</b> ({round(100 * (record['confidence'] or 0))}% sure)" if answer
            else f"Handed to a person: {esc(v.get('escalation') or 'no verified answer')}")
    why = "".join(f"<li><b>{esc(s)}</b>: {esc(r)}</li>" for s, r in (v.get("why_not") or {}).items())
    told = (f"<p><b>Thanks: recorded as {esc(record['feedback'])}"
            f"{' (it was ' + esc(record['actual']) + ')' if record['actual'] else ''}.</b></p>") if record["feedback"] else ""
    form = "" if record["feedback"] else (
        f'<form method="post" action="/incidents/{esc(record["id"])}/feedback">'
        f'<input type="hidden" name="t" value="{esc(given)}">'
        '<p><button name="verdict" value="right">Right</button> '
        '<label>or it was <input name="actual" maxlength="80" placeholder="the real cause"></label> '
        '<button name="verdict" value="wrong">Wrong</button></p></form>')
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><title>Sherlog · {esc(record["title"])}</title>'
            f'<link rel="stylesheet" href="/static/shared.css"></head><body><main id="main">'
            f'<h1>{esc(record["title"])}</h1><p>{head}</p>'
            f'{"<p><b>Possible tampering:</b> " + esc(shield.warning(v["tampering"])) + "</p>" if v.get("tampering") else ""}'
            f'{"<h2>Who feels it</h2><p>" + esc(impact.text(v["impact"])) + "</p>" if v.get("impact") else ""}'
            f'{"<p>" + esc((v.get("causes") or [{}])[0].get("reason", "")) + "</p>" if v.get("causes") else ""}'
            f'{"<h2>Why not the others</h2><ul>" + why + "</ul>" if why else ""}'
            f'{_changes_list(v.get("changes") or [])}'
            f'{"<p>Saved.</p>" if saved else ""}{told}{form}</main></body></html>')


@app.get("/incidents/{incident_id}", response_class=HTMLResponse)
def incident_page(incident_id: str, t: str = "", saved: int = 0) -> HTMLResponse:
    """A reported verdict, from the link in its Slack message (the link's token is the only key)."""
    if not history.configured() or not history.token_ok(incident_id, t, _lab_secret()):
        raise HTTPException(404, "No such incident.")
    record = history.get(history.connect(), incident_id)
    if record is None:
        raise HTTPException(404, "No such incident.")
    return HTMLResponse(_incident_page(record, t, bool(saved)))


@app.post("/incidents/{incident_id}/feedback")
async def incident_feedback(incident_id: str, request: Request) -> Response:
    """The team's answer on a verdict: right, or wrong and what it really was."""
    form = urllib.parse.parse_qs((await _read_body(request)).decode(errors="replace"))
    given, choice = (form.get("t") or [""])[0], (form.get("verdict") or [""])[0]
    if not history.configured() or not history.token_ok(incident_id, given, _lab_secret()):
        raise HTTPException(404, "No such incident.")
    if choice not in ("right", "wrong"):
        raise HTTPException(422, "Choose right or wrong.")
    if not history.give_feedback(history.connect(), incident_id, choice == "right", (form.get("actual") or [""])[0],
                                 time.time()):
        raise HTTPException(404, "No such incident.")
    query = urllib.parse.urlencode({"t": given, "saved": 1})
    return Response(status_code=303, headers={"Location": f"/incidents/{incident_id}?{query}"})


@app.post("/api/hooks/alertmanager", status_code=202)
async def alertmanager_hook(request: Request) -> dict:
    """An Alertmanager webhook (receiver with authorization credentials = SHERLOG_HOOK_SECRET). The firing group is
    investigated once, on the team's own telemetry, and the verdict goes to Slack; the answer here is immediate."""
    secret = os.environ.get("SHERLOG_HOOK_SECRET", "")
    if not secret:
        raise HTTPException(503, "Alert hooks are off on this server (no SHERLOG_HOOK_SECRET).")
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {secret}".encode()):
        raise HTTPException(401, "Wrong or missing Authorization header.")
    try:
        source = connect.source_from_env()
    except ValueError as exc:
        raise HTTPException(503, str(exc))
    if source is None:
        raise HTTPException(503, "No metrics store is configured on this server (SHERLOG_PROM_URL).")
    if not (_live_enabled() and notify.redis_configured() and notify.slack_configured()):
        raise HTTPException(503, "Alert hooks need live mode, Redis and a Slack webhook on this server.")
    outage = alerts.outage_of(await _read_capped(request, alerts.AlertmanagerPayload))
    if outage is None:
        return {"accepted": False, "reason": "nothing in this call is firing"}
    if not notify.once(f"alert:{outage.key}", ALERT_DEDUPE_SECONDS):
        return {"accepted": False, "reason": "this outage is already being investigated"}
    if not _alert_run_allowed():
        return {"accepted": False, "reason": "today's alert investigations are used up"}
    site = str(request.base_url).rstrip("/")
    _in_background(lambda: _investigate_outage(outage, source, site, time.time()))
    return {"accepted": True, "outage": outage.key}


class ChaosRequest(BaseModel):
    service: Literal[REAL_SERVICES]
    fault: Literal[chaos_script.FAULTS]
    model: Literal[(*investigate.MODELS, investigate.AUTO)] = "auto"


class LabRequest(BaseModel):
    lab: str = Field(max_length=2000)


def _chaos_enabled() -> bool:
    """Live runs are on and the owner switched the real-system lab on too (SHERLOG_CHAOS=on): it also runs a
    Vercel Sandbox for about two minutes per run."""
    return _live_enabled() and os.environ.get("SHERLOG_CHAOS", "off").strip().lower() == "on"


_LOCAL_LAB = chaoslab.LocalBackend()


def _lab_backend() -> chaoslab.Backend:
    # SHERLOG_CHAOS_LAB=local runs the same processes on this machine: for development, no sandbox
    return _LOCAL_LAB if os.environ.get("SHERLOG_CHAOS_LAB") == "local" else chaoslab.SandboxBackend()


def _lab_secret() -> bytes:
    """Signs lab tokens. SHERLOG_LAB_SECRET, else derived from the API key, which every instance shares."""
    secret = os.environ.get("SHERLOG_LAB_SECRET") or os.environ.get("ANTHROPIC_API_KEY") or ""
    return hashlib.sha256(b"sherlog-lab:" + secret.encode()).digest()


def _lab(request: Request, token: str) -> dict:
    """The lab a token names, after the same checks as starting one; 404 for a token this server did not sign."""
    if not _chaos_enabled():
        raise HTTPException(503, "The real-system lab is off on this server. Try a recorded outage.")
    claims = chaoslab.verify(token, _lab_secret())
    if claims is None:
        raise HTTPException(404, "No such run, or it has expired. Start a new one.")
    if oidc := request.headers.get("x-vercel-oidc-token"):
        # ponytail: the SDK's env fallback; one token per project, so concurrent requests set the same value
        os.environ["VERCEL_OIDC_TOKEN"] = oidc
    return claims


@app.post("/api/chaos")
def chaos_start(body: ChaosRequest, request: Request) -> dict:
    """Start a real running system (eight processes in a Vercel Sandbox) with a fault in one service. Returns a
    signed lab token for the next steps; see chaoslab.py for why a run is four short requests, not one stream."""
    if not _chaos_enabled():
        raise HTTPException(503, "The real-system lab is off on this server. Try a recorded outage.")
    if paused := _model_refusal(body.model):
        raise HTTPException(403, paused)
    refusal = _take_live_slot(_client_ip(request))
    if refusal:
        raise HTTPException(429, refusal)
    if oidc := request.headers.get("x-vercel-oidc-token"):
        os.environ["VERCEL_OIDC_TOKEN"] = oidc
    try:
        lab = _lab_backend().start(body.service, body.fault)
    except Exception:
        log.exception("chaos lab did not start: %s %s", body.service, body.fault)
        raise HTTPException(503, "The real system could not start. Try again, or a recorded outage.")
    claims = {"lab": lab, "service": body.service, "fault": body.fault, "model": body.model}
    return {"lab": chaoslab.sign(claims, _lab_secret())}


@app.get("/api/chaos/events")
def chaos_events(request: Request, lab: str = Query(max_length=2000), start: int = Query(0, ge=0)) -> dict:
    """The real system's readings since line `start`, as console events, and where to read next."""
    claims = _lab(request, lab)
    return chaoslab.poll(_lab_backend(), claims["lab"], start)


@app.post("/api/chaos/investigate")
def chaos_investigate(body: LabRequest, request: Request) -> Response:
    """Once the window is recorded: the agent investigates it (a stream as short as any live run), then its
    answer is rolled back on the running system. Once per run."""
    claims = _lab(request, body.lab)
    client, model = _live_client(), investigate.MODELS.get(claims["model"], investigate.AUTO)

    def investigator(inc: sim.Incident) -> Iterator[dict]:
        events = investigate.incident_events(inc, client=client, model=model)
        # the lab's events as they were: another app reads them
        return _enrich((e for e in events if e["type"] != "truth"), inc, who_feels=False)

    events = chaoslab.investigate(_lab_backend(), claims["lab"], investigator)
    if notify.redis_configured():  # no request stays open: the investigation runs on, the browser polls its events
        _in_background(lambda: _push_investigation(claims["lab"], events))
        return JSONResponse({"polling": True})
    return StreamingResponse(
        _sse(events),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


LAB_AGENT_TTL = 900  # a lab's investigation events outlive the lab itself, never long


def _agent_key(lab: str) -> str:
    return f"sherlog:lab-agent:{hashlib.sha256(lab.encode()).hexdigest()[:24]}"


def _push_investigation(lab: str, events: Iterator[dict]) -> None:
    """Every event of a lab's investigation into a Redis list the browser polls, then an end marker."""
    _push_events(_agent_key(lab), events)


def _push_events(key: str, events: Iterator[dict]) -> None:
    """Every event into a Redis list a client polls, then the end marker; a failure ends the list with a reason."""
    def push(event: dict) -> None:
        if notify.redis(["RPUSH", key, json.dumps(event)]) == 1:
            notify.redis(["EXPIRE", key, LAB_AGENT_TTL])

    try:
        for event in events:
            push(event)
    except Exception:
        log.exception("lab investigation failed")
        push({"type": "error", "message": STREAM_FAILED})
    push({"type": "agent_end"})


def _job_key(job: str) -> str:
    return f"sherlog:job:{hashlib.sha256(job.encode()).hexdigest()[:24]}"


@app.post("/api/jobs/investigate", status_code=202)
async def job_investigate(request: Request) -> dict:
    """POST /api/investigate without holding a request open: a signed job token at once, the same events read
    afterwards from GET /api/jobs/events. For clients whose calls must end in seconds, such as the Jira app."""
    if not _live_enabled():
        raise HTTPException(503, "Live mode is off on this server. POST the incident to /api/triage for the no-AI checks.")
    if not notify.redis_configured():
        raise HTTPException(503, "This server keeps no shared state, so it cannot run jobs; use POST /api/investigate.")
    body = await _read_capped(request, InvestigateRequest)
    return _start_job(request, byo.to_incident(body.incident), body.model)


def _start_job(request: Request, incident: sim.Incident, model: str,
               read_deploys: Callable[[], tuple[sim.Deploy, ...]] | None = None) -> dict:
    """Start an investigation in the background and hand back its signed job token, after the live checks.
    `read_deploys` is asked for the recent deploys in the background, after the verdict (see _enrich)."""
    if incident.alarm is None:
        raise HTTPException(422, "No alarm fired in this telemetry, so there is nothing to investigate.")
    if paused := _model_refusal(model):
        raise HTTPException(403, paused)
    refusal = _take_live_slot(_client_ip(request))
    if refusal:
        raise HTTPException(429, refusal)
    job = secrets.token_urlsafe(16)
    events = investigate.incident_events(incident, client=_live_client(),
                                         model=investigate.MODELS.get(model, investigate.AUTO))
    untold = _enrich((e for e in events if e["type"] != "truth"), incident, read_deploys)
    _in_background(lambda: _push_events(_job_key(job), untold))
    return {"job": chaoslab.sign({"job": job}, _lab_secret())}


# --- monitoring stores: an integration names its team's Prometheus, Sherlog reads the 10 minutes before ----------

SOURCE_LOOKBACK_SECONDS = 24 * 3600  # an incident up to a day old can still be investigated from its store
SOURCE_CLOCK_SKEW_SECONDS = 60


class SourceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(max_length=500)
    token: str | None = Field(default=None, max_length=4000)
    config: dict | None = None


class SourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: SourceSpec
    end: float | None = None  # unix seconds, the incident's moment; now when omitted
    model: Literal[(*investigate.MODELS, investigate.AUTO)] = "auto"


def _is_demo_store(url: str, request: Request) -> bool:
    parts = urllib.parse.urlsplit(url.strip().rstrip("/"))
    return parts.path == demoprom.PATH and parts.hostname in {request.url.hostname, "sherlog-jade.vercel.app"}


def _store_reader(request: Request, body: SourceRequest, end: float) -> tuple[connect.Source, connect.Fetch, bool]:
    """The named store and how to query it, (source, fetch, demo): Sherlog's own demo store is answered in-process, as
    it is at `end`; any other needs the partner key, since the server fetches it."""
    if _is_demo_store(body.source.url, request):
        source = connect.Source(url=body.source.url, queries=demoprom.QUERIES, simulated=True)
        return source, (lambda url: demoprom.fetch(url, end)), True
    if _partner_site(request) is None:
        raise HTTPException(403, "Only a trusted integration may name its own store; try Sherlog's demo store.")
    try:
        source = connect.source_from_request(body.source.url, body.source.config, body.source.token)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return source, connect.safe_fetch(source), False


async def _store_document(request: Request, body: SourceRequest) -> tuple[dict, float, bool]:
    """The incident document for the 10 minutes before `end`, read from the named store: (doc, end, demo).
    Sherlog's own demo store is answered in-process; any other needs the partner key, since the server fetches it."""
    now = time.time()
    end = now if body.end is None else body.end
    if not now - SOURCE_LOOKBACK_SECONDS <= end <= now + SOURCE_CLOCK_SKEW_SECONDS:
        raise HTTPException(422, "end must be within the last day.")
    source, fetch, demo = _store_reader(request, body, end)
    try:
        doc = await asyncio.to_thread(connect.fetch_document, source, end, fetch)
    except (ValueError, OSError) as exc:
        raise HTTPException(502, f"Could not read the store: {exc}") from None
    return doc, end, demo


@app.get(demoprom.PATH + "/api/v1/query_range")
def demo_query_range(query: str = Query(max_length=200), start: float = Query(), end: float = Query()) -> dict:
    """Sherlog's demo store, Prometheus-compatible: the simulated shop, with this hour's outage in progress now."""
    if end - start > SOURCE_LOOKBACK_SECONDS:
        raise HTTPException(422, "Ask for at most a day at a time.")
    now = time.time()
    return demoprom.answer(query, start, end, now - now % sim.TICK_SECONDS)


@app.get(demoprom.PATH + "/api/v1/query")
def demo_query(query: str = Query(max_length=400), at: float | None = Query(default=None, alias="time")) -> dict:
    """Sherlog's demo store's instant query: who calls whom in the shop (the service-graph metric) and when its
    services were deployed (kube-state-metrics), for the outage in progress at `time`, now when omitted."""
    now = time.time()
    at = now if at is None else at
    if not now - SOURCE_LOOKBACK_SECONDS <= at <= now + SOURCE_CLOCK_SKEW_SECONDS:
        raise HTTPException(422, "time must be within the last day.")
    return demoprom.instant(query, at)


@app.get(demoprom.PATH + "/truth")
def demo_truth(at: float = Query()) -> dict:
    """What the demo store broke for the outage at `at`: for showing after an investigation, never to the agent."""
    return demoprom.truth(at)


@app.post("/api/sources/check")
async def source_check(request: Request) -> dict:
    """Test a store before saving it: read the 10 minutes before `end` and say what was found, with no AI."""
    body = await _read_capped(request, SourceRequest)
    doc, end, demo = await _store_document(request, body)
    incident = byo.to_incident(byo.IncidentDoc.model_validate(doc))
    abnormal = [s for s in sim.zscore_ranking(incident) if investigate._sustained(incident, s)][:5]
    return {"services": list(incident.services), "alarm": incident.alarm is not None, "abnormal": abnormal,
            "demo": demo, "end": end}


class FixRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: SourceSpec
    end: float  # the moment of the incident that was investigated
    rolled_back: str = Field(min_length=1, max_length=80)  # the service the team rolled back


@app.post("/api/sources/verify-fix")
async def verify_fix(request: Request) -> dict:
    """After the team rolled back Sherlog's answer: has the outage stopped? A team's store is read twice, the
    incident's window for its healthy baseline and the last ten minutes now, and every reading's last minute is
    compared with that baseline. `partly`: not cleared, but only another service's CPU or memory is still up, one that
    slowed nobody down (fixcheck.symptoms_stopped). Sherlog's demo store has no "now" of its own, so its hour's outage
    is replayed with the service rolled back, the proof the lab uses. No AI is involved."""
    body = await _read_capped(request, FixRequest)
    if _is_demo_store(body.source.url, request):
        now = time.time()
        if not now - SOURCE_LOOKBACK_SECONDS <= body.end <= now + SOURCE_CLOCK_SKEW_SECONDS:
            raise HTTPException(422, "end must be within the last day.")
        if body.rolled_back not in sim.SERVICES:
            raise HTTPException(422, f"{body.rolled_back} is not a service of the demo shop.")
        root, fault, seed = demoprom.scenario(body.end)
        check = investigate.rollback_check(sim.simulate(root, fault, seed), body.rolled_back)
        return {"cleared": check["proves"], "still_abnormal": check["still_abnormal"], "demo": True,
                "method": "replay"}
    before_doc, _, _ = await _store_document(request, SourceRequest(source=body.source, end=body.end))
    after_doc, now, _ = await _store_document(request, SourceRequest(source=body.source))
    before = byo.to_incident(byo.IncidentDoc.model_validate(before_doc))
    if not fixcheck.has_baseline(before):
        raise HTTPException(422, "The incident's 10 minutes show nothing abnormal at their end against their first 5, so "
                                 "there is no healthy baseline to judge the fix by. Investigate again with the time the "
                                 "incident started, then check the fix.")
    still = fixcheck.still_abnormal(before, byo.to_incident(byo.IncidentDoc.model_validate(after_doc)))
    partly = {"partly": True} if fixcheck.symptoms_stopped(before, still, body.rolled_back) else {}
    return {"cleared": not still, **partly, "still_abnormal": still, "demo": False, "method": "monitoring",
            "checked_at": now}


@app.post("/api/jobs/investigate-source", status_code=202)
async def job_investigate_source(request: Request) -> dict:
    """Investigate the 10 minutes before `end` straight from a monitoring store, as a polled job (see
    /api/jobs/investigate). The answer says whether the store was Sherlog's demo, whose truth can be read after."""
    if not _live_enabled():
        raise HTTPException(503, "Live mode is off on this server.")
    if not notify.redis_configured():
        raise HTTPException(503, "This server keeps no shared state, so it cannot run jobs.")
    body = await _read_capped(request, SourceRequest)
    doc, end, demo = await _store_document(request, body)
    incident = byo.to_incident(byo.IncidentDoc.model_validate(doc))
    source, fetch, _ = _store_reader(request, body, end)
    # the store's deploys are read in the background, after the verdict: this answer comes back no later than before
    started = _start_job(request, incident, body.model,
                         lambda: connect.read_deploys(source, end, fetch, incident.services))
    return {**started, "demo": demo, "end": end}


@app.get("/api/jobs/events")
def job_events(job: str = Query(max_length=2000), start: int = Query(0, ge=0)) -> dict:
    """A job's events since `start`, as the background run records them; the last is {"type": "agent_end"}."""
    claims = chaoslab.verify(job, _lab_secret())
    if not claims or "job" not in claims:
        raise HTTPException(404, "No such job, or it has expired.")
    if not notify.redis_configured():
        raise HTTPException(503, "This server keeps no shared state, so it cannot run jobs.")
    raw = notify.redis(["LRANGE", _job_key(claims["job"]), start, -1]) or []
    return {"events": [json.loads(item) for item in raw], "next": start + len(raw)}


@app.get("/api/chaos/agent")
def chaos_agent(request: Request, lab: str = Query(max_length=2000), start: int = Query(0, ge=0)) -> dict:
    """A lab's investigation events since `start`, as the background run records them; ends with agent_end."""
    claims = _lab(request, lab)
    if not notify.redis_configured():
        raise HTTPException(503, "This server streams investigations instead; there is nothing to poll.")
    raw = notify.redis(["LRANGE", _agent_key(claims["lab"]), start, -1]) or []
    return {"events": [json.loads(item) for item in raw], "next": start + len(raw)}


def _lab_to_slack() -> bool:
    """The owner's demo switch: lab runs report to the team's Slack too (off by default, so visitors' runs never
    reach the channel)."""
    return os.environ.get("SHERLOG_LAB_TO_SLACK", "off").strip().lower() == "on" and notify.slack_configured()


def _report_lab(truth: dict, verdict: dict, rollback: dict, site: str, lab: str) -> None:
    """A lab run's verdict to Slack, with what the real rollback did, and kept in the history like an alert's."""
    outage = alerts.Outage(key=hashlib.sha256(lab.encode()).hexdigest()[:32],
                           names=(f"Real system: {truth['service']} {truth['fault']}",))
    stopped = rollback.get("proves")
    proof = (f":white_check_mark: Rolled back `{rollback['service']}` on the running system: the outage stopped."
             if stopped else f":x: Rolled back `{rollback['service']}` on the running system: the outage kept going.")
    link = None
    if history.configured():
        incident_id = f"lab-{outage.key[:12]}"
        try:
            history.save(history.connect(), incident_id, "lab", outage.names[0], verdict, time.time())
            link = f"{site}/incidents/{incident_id}?t={history.token(incident_id, _lab_secret())}"
        except Exception:
            log.exception("could not keep lab incident %s", incident_id)
    notify.post_slack(alerts.slack_message(outage, verdict, site, None, link, proof))


DUELS_KEY = "sherlog:duels"


def _lab_truth(backend: chaoslab.Backend, claims: dict) -> dict:
    """What was really broken: in the token for a visitor's own pick, in the lab for Moriarty's (a token is readable
    by whoever holds it, and Moriarty's plan must stay hidden until the end)."""
    if not claims.get("moriarty"):
        return {"service": claims["service"], "fault": claims["fault"], "decoy": None}
    return json.loads(backend.get(claims["lab"], "plan.json") or "null")


def _past_duels() -> list[dict]:
    if not notify.redis_configured():
        return []
    try:
        return [json.loads(item) for item in notify.redis(["LRANGE", f"{DUELS_KEY}:past", 0, moriarty.MAX_PAST - 1])]
    except Exception:
        log.exception("past duels unavailable")
        return []


def _record_duel(plan: dict, sherlog_won: bool) -> dict:
    """The duel into the shared score and Moriarty's memory; the score, or this duel alone without Redis."""
    alone = {"sherlog": int(sherlog_won), "moriarty": int(not sherlog_won)}
    if not notify.redis_configured():
        return alone
    try:
        notify.redis(["LPUSH", f"{DUELS_KEY}:past", json.dumps({**plan, "sherlog_won": sherlog_won})])
        notify.redis(["LTRIM", f"{DUELS_KEY}:past", 0, moriarty.MAX_PAST - 1])
        notify.redis(["INCR", f"{DUELS_KEY}:{'sherlog' if sherlog_won else 'moriarty'}"])
        return {side: int(notify.redis(["GET", f"{DUELS_KEY}:{side}"]) or 0) for side in alone}
    except Exception:
        log.exception("duel score unavailable")
        return alone


class MoriartyRequest(BaseModel):
    model: Literal[(*investigate.MODELS, investigate.AUTO)] = "auto"


@app.post("/api/moriarty")
def moriarty_start(body: MoriartyRequest, request: Request) -> dict:
    """Moriarty, a villain agent, designs an outage to fool Sherlog (which service, which fault, which decoy),
    learning from past duels; the real system runs it. Sherlog then investigates blind through the lab's steps."""
    if not _chaos_enabled():
        raise HTTPException(503, "The real-system lab is off on this server. Try a recorded outage.")
    if paused := _model_refusal(body.model):
        raise HTTPException(403, paused)
    refusal = _take_live_slot(_client_ip(request))
    if refusal:
        raise HTTPException(429, refusal)
    if oidc := request.headers.get("x-vercel-oidc-token"):
        os.environ["VERCEL_OIDC_TOKEN"] = oidc
    plan = moriarty.design(_live_client(), _past_duels())
    decoy = {"service": plan.decoy, "kind": plan.decoy_kind} if plan.decoy else None
    backend = _lab_backend()
    try:
        lab = backend.start(plan.service, plan.fault, decoy)
        backend.put(lab, "plan.json", json.dumps({"service": plan.service, "fault": plan.fault, "decoy": plan.decoy,
                                                  "decoy_kind": plan.decoy_kind}))
    except Exception:
        log.exception("moriarty's lab did not start")
        raise HTTPException(503, "The real system could not start. Try again, or a recorded outage.")
    claims = {"lab": lab, "model": body.model, "moriarty": True}
    return {"lab": chaoslab.sign(claims, _lab_secret()), "taunt": plan.taunt}


@app.post("/api/chaos/judge")
def chaos_judge(body: LabRequest, request: Request) -> dict:
    """Once the rollback's readings are in: did the outage stop? Then the truth. Ends the run."""
    claims = _lab(request, body.lab)
    backend = _lab_backend()
    truth = _lab_truth(backend, claims)
    if truth is None:
        raise HTTPException(404, "No such run, or it has expired. Start a new one.")
    # the owner's demo switch never forwards an integration's runs (a Jira site's drills are that site's business)
    to_slack = _lab_to_slack() and _partner_site(request) is None
    saved = json.loads(backend.get(claims["lab"], "verdict.json") or "null") if to_slack else None
    events = chaoslab.judge(backend, claims["lab"], truth["service"], truth["fault"], truth["decoy"])
    rollback = next((e for e in events if e["type"] == "real_rollback"), None)
    found = next((e for e in events if e["type"] == "truth"), None)
    if claims.get("moriarty") and found and rollback:
        won = bool(found["ai_top1"] and rollback.get("proves"))
        events.append({"type": "duel", "sherlog_won": won, "score": _record_duel(truth, won),
                       "decoy_kind": truth.get("decoy_kind"), "handed_over": found["ai_answer"] is None,
                       "suspect_right": found["rolled_back"] == truth["service"]})
    if saved and saved.get("verdict") and rollback:
        try:
            _report_lab(truth, saved["verdict"], rollback, str(request.base_url).rstrip("/"), claims["lab"])
        except Exception:
            log.exception("lab report to slack failed")
    return {"events": events}


# --- the MCP connector: the free, read-only parts of Sherlog as tools for Claude and other MCP clients -------------
# The protocol is in mcp_server.py; docs/mcp.md says how to connect. No tool calls Claude, so none needs a key or a
# live run, and none is limited beyond the body-size cap the upload routes have.

MCP_INSTRUCTIONS = (
    "Sherlog is an AI on-call investigator that has to prove its answer, benchmarked on 252 benchmark outages of a "
    "public benchmark and on a simulated 11-service shop. These tools are free and read-only: none calls Claude or "
    "needs a key. To investigate an outage yourself, pass the same incident to every tool ({\"recorded\": 41} for a "
    "recorded outage, {\"sample\": \"shop\"} or {\"sample\": \"custom\"}, or {\"document\": ...} for your own "
    "telemetry): start with top_anomalies, dig in with get_metric, get_logs and get_dependencies, and cite the call "
    "id each result starts with. Before you answer, call check_answer: Sherlog's code re-runs every cited call, "
    "rejects a suspect its citations do not show abnormal, hands an answer under 80% confidence to a human, and "
    "checks the answer's blast radius and a replay with it rolled back. Report its decision as it is. "
    "get_recorded_verdict and reveal_truth show a recorded outage's answer, so call them only after check_answer; "
    "the investigate_outage prompt has the steps. benchmark_summary gives the headline numbers and their caveats; "
    "list_recorded_outages lists the recorded investigations; sample_incident and triage_incident run the no-AI "
    "checks on telemetry in the sherlog-incident/1 format.")
HEADLINE_METHODS = ("one-shot", "haiku", "sonnet", "agent", "auto")  # the README's results table, in its order


class _NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _ReplayArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    number: int = Field(ge=1, description="The recorded outage's number, as list_recorded_outages lists it.")


class _SampleArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    graph: Literal["shop", "custom"] = Field(
        "shop", description="shop: the simulated shop's 11 services. custom: six of them under other names, with "
                            "their own call graph in calls.")


class _TriageArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    incident: byo.IncidentDoc = Field(
        description="A sherlog-incident/1 document, checked as POST /api/triage checks it: sample_incident returns "
                    "one, and docs/bring-your-own.md describes the format.")


def _tool(args: type[BaseModel], run: Callable[[BaseModel], dict], title: str, description: str) -> mcp_server.Tool:
    """A tool whose arguments are checked as an upload is, with the same messages, each path under arguments."""
    def call(arguments: dict) -> dict:
        try:  # through JSON, so a number or a string is read exactly as the upload routes read it
            parsed = args.model_validate_json(json.dumps(arguments))
        except ValidationError as exc:
            answer = _bad_input([{"loc": ["arguments", *e["loc"]], "msg": e["msg"]}
                                 for e in exc.errors(include_url=False, include_context=False, include_input=False)])
            raise mcp_server.ToolError(answer["detail"], answer) from None
        return run(parsed)

    return mcp_server.Tool(title, description, args.model_json_schema(), call)


def _replay_entry(number: int) -> dict:
    """A recorded outage's record and whether it is a caught wrong answer; a tool error if there is none."""
    entries = _replays()
    if number > len(entries):
        raise mcp_server.ToolError(f"No recorded outage with that number: they are numbered 1 to {len(entries)}.")
    return entries[number - 1]


def _recorded_verdict(args: _ReplayArgs) -> dict:
    _replay_entry(args.number)
    listed, events = replays(), replay(args.number)
    verdict = next((e for e in events if e["type"] == "verdict"), None)
    return {
        **listed[args.number - 1],
        "tool_calls": [{k: e[k] for k in ("id", "name", "args", "text")} for e in events if e["type"] == "tool"],
        "verdict": verdict and {k: v for k, v in verdict.items() if k != "type"},
        "truth": {k: v for k, v in events[-1].items() if k != "type"},
    }


def _method_scores(s: dict) -> dict:
    right = round((s["right_when_answered"] or 0) * s["answered"])  # as bench.gate_table counts them
    return {"label": s["label"], "cause_first": s["agent_ac1"], "answered_alone": s["answered"],
            "wrong_answers": s["answered"] - right, "median_cost_usd": s["median_cost_usd"],
            "rollback_caught_wrong": s["rollback_caught"], "rollback_rejected_right": s["rollback_wrongly_rejected"],
            "vs_call_graph_rule": {"only_method_right": s["only_agent_right_vs_graph"],
                                   "only_rule_right": s["only_graph_right"], "mcnemar_p": s["graph_mcnemar_p"]}}


def _benchmark(ev: dict, prefix: str, seed_base: int) -> dict:
    opus = ev[f"{prefix}agent"]  # the Opus agent's rows carry the no-AI controls, computed on the same outages
    return {
        "outages": opus["outages"],
        "seeds": f"{seed_base}-{seed_base + opus['outages'] - 1}",
        "no_ai": {"zscore_cause_first": opus["baseline_ac1"], "robust_zscore_cause_first": opus["robust_ac1"],
                  "call_graph_rule_cause_first": opus["graph_ac1"], "call_graph_rule_wrong": opus["graph_wrong"]},
        "methods": {v: _method_scores(ev[f"{prefix}{v}"]) for v in HEADLINE_METHODS},
    }


def _benchmark_summary(_: BaseModel) -> dict:
    ev = _evidence()
    normal, hard = _benchmark(ev, "", bench.SEED_BASE), _benchmark(ev, "hard-", bench.HARD_SEED_BASE)
    vs_rule = [b["methods"]["agent"]["vs_call_graph_rule"] for b in (normal, hard)]
    return {
        "real_outages": {**_real_benchmark(), "note": "AC@k: the root-cause service is among a method's first k, "
                         "scored by the benchmark's own evaluator; Avg@5: the mean of AC@1 to AC@5. The published "
                         "baselines were re-run on the same cases with the benchmark's own runner."},
        "source": "normal and hard: the controlled benchmark on the simulated shop, in runs/evidence.json, scored by "
                  "`python bench.py --report` with no API calls. cause_first: the true cause ranked first with its "
                  "citations verified.",
        "normal": normal,
        "hard": {**hard, "note": "adds a decoy: a service with a harmless anomaly that starts with the fault"},
        "caveats": [
            "Benchmark outages: one benchmark suite of injected faults (one root cause each, at a known time) and one "
            "live run per case. The cases are public, so they may be in the models' training data; "
            "docs/real-benchmark.md checks for a learned prior and finds no sign of one, though that cannot rule one "
            "out.",
            "The controlled benchmark's telemetry is simulated: a shop this project wrote. The no-AI rules run on the "
            "same data, so the comparisons are fair, but the absolute numbers are optimistic.",
            "In the simulator, rolling back the true cause is exactly what clears the fault, so the rollback numbers "
            "measure the gate, not accuracy in the field. Uploaded telemetry gets no rollback test.",
            f"On the controlled benchmark, the Opus agent's edge over the no-AI call-graph rule is small: only the "
            f"agent was right in {vs_rule[0]['only_method_right']} normal and {vs_rule[1]['only_method_right']} hard outages, only the "
            f"rule in {vs_rule[0]['only_rule_right']} and {vs_rule[1]['only_rule_right']} (exact McNemar "
            f"p = {vs_rule[0]['mcnemar_p']:.2g} and {vs_rule[1]['mcnemar_p']:.2g}).",
            f"The benchmarks are small: one hard-mode outage moves a score by {100 / hard['outages']:.1f} points.",
            "Auto was not run on its own: its rows apply the live route's handoff rule to the recorded Haiku and Opus "
            "runs on the same outages.",
        ],
    }


# --- Sherlog as an MCP investigator: the caller's own model investigates, Sherlog's code checks its answer -----------
# The tools and the gate are in mcp_investigation.py; here they meet the recorded outages and the samples.

@lru_cache(maxsize=2)
def _sample_case(graph: str) -> inquiry.Case:
    return inquiry.sample_case(graph, _sample_incident(graph))


def _case(spec: inquiry.IncidentSpec) -> inquiry.Case:
    if spec.recorded is not None:
        return inquiry.recorded_case(spec.recorded, _replay_entry(spec.recorded)["record"])
    if spec.sample is not None:
        return _sample_case(spec.sample)
    return inquiry.document_case(spec.document)


def _look(tool: str) -> Callable[[inquiry.Look], dict]:
    return lambda args: inquiry.look(_case(args.incident), tool, args.call_args())


def _reveal_truth(args: inquiry.RevealArgs) -> dict:
    entry = _replay_entry(args.recorded)
    record, caught = entry["record"], entry["caught"]
    verdict = next((e for e in record["events"] if e["type"] == "verdict"), {})
    return {
        "recorded": args.recorded, "root": record["root"], "fault": record["fault"],
        "hard": bool(record.get("hard")), "decoy": record["truth"].get("decoy"),
        "sherlog": {"model": record.get("model", bench.OPUS), "answer": verdict.get("answer"),
                    "escalation": verdict.get("escalation"),
                    "suspects": [{k: c[k] for k in ("service", "confidence", "verified")}
                                 for c in verdict.get("causes", [])],
                    "right": verdict.get("answer") == record["root"], "caught": caught},
        "zscore_top3": record["truth"]["baseline"],
    }


INVESTIGATION_TOOLS = {
    "top_anomalies": (inquiry.Look, _look("top_anomalies")),
    "get_metric": (inquiry.MetricLook, _look("get_metric")),
    "get_logs": (inquiry.ServiceLook, _look("get_logs")),
    "get_dependencies": (inquiry.ServiceLook, _look("get_dependencies")),
    "check_answer": (inquiry.CheckArgs, lambda args: inquiry.check(_case(args.incident), args.suspects)),
    "reveal_truth": (inquiry.RevealArgs, _reveal_truth),
}
INVESTIGATE_PROMPT = mcp_server.Prompt(
    *inquiry.PROMPT, inquiry.PROMPT_ARGUMENTS,
    lambda arguments: inquiry.prompt_text(inquiry.outage_spec(arguments.get("outage", inquiry.DEFAULT_OUTAGE),
                                                              len(_replays()))))

MCP = mcp_server.Server("sherlog", _version(), MCP_INSTRUCTIONS, {
    "list_recorded_outages": _tool(
        _NoArgs, lambda _: {"outages": replays()}, "List the recorded outages",
        "Every recorded investigation that replays for free: its number, whether it ran in hard mode (with a decoy), "
        "whether it is a confident wrong answer the rollback replay caught, and the Claude model that investigated. "
        "Numbered, not named, so the culprit stays hidden. The Opus agent's runs come first (#41 is the README's "
        "walk-through), the caught wrong answers last."),
    "get_recorded_verdict": _tool(
        _ReplayArgs, _recorded_verdict, "Get a recorded verdict and its checks",
        "One recorded investigation: the agent's tool calls (ids c0, c1, ... with the text each returned), its "
        "verdict (suspects with confidence, the cited call ids and whether plain code verified each citation, the "
        "answer or the hand-over to a human, a ticket note and a customer update), the blast-radius check (does the "
        "answer explain every abnormal service), the rollback replay (does the outage stop with the answer rolled "
        "back) and the truth: the real cause, and what the no-AI z-score ranking said. Recorded, so no AI runs."),
    "triage_incident": _tool(
        _TriageArgs, lambda args: byo.triage(byo.to_incident(args.incident)), "Triage telemetry without AI",
        "The no-AI checks on 10 minutes of telemetry, as POST /api/triage runs them: the tick the alarm fired at "
        "(null if none), the z-score and robust z-score rankings, and the blast-radius check of the z-score ranking's "
        "top suspect, whose `better` names a service that explains more of the outage. Without `calls` the services "
        "are the shop's 11; with `calls` they are your own 2 to 80, and `metrics` may name your own metrics. A full "
        "document is large (the shop sample is "
        "about 42 KB of JSON), so for a big export POST it to /api/triage instead."),
    "sample_incident": _tool(
        _SampleArgs, lambda args: _sample_incident(args.graph), "Get a sample incident",
        "One simulated outage as a sherlog-incident/1 document with the culprit removed, ready for triage_incident: "
        "graph=shop (11 services, about 42 KB of JSON) or graph=custom (6 renamed services with their own call graph, "
        "about 27 KB). On the shop sample the z-score ranking blames cart, a loud victim; the blast-radius check "
        "points at cache, the real cause."),
    "benchmark_summary": _tool(
        _NoArgs, _benchmark_summary, "Summarize the benchmark",
        "The headline numbers. First, 252 outages of a public benchmark (three real microservice systems): how "
        "often Sherlog and the best published baselines, re-run on the same cases, ranked the root cause first, "
        "case-by-case tests and the cost. Then, from runs/evidence.json, 132 normal and 44 hard-mode simulated "
        "outages: how often each method named the true cause first, answered alone and answered wrong, its median "
        "cost, what the rollback replay caught, each method against the no-AI call-graph rule outage by outage, the "
        "no-AI baselines, and the caveats that bound these numbers."),
    **{name: _tool(args, run, *inquiry.DESCRIPTIONS[name]) for name, (args, run) in INVESTIGATION_TOOLS.items()},
}, {"investigate_outage": INVESTIGATE_PROMPT})


@app.post("/mcp")
async def mcp_endpoint(request: Request) -> Response:
    """The MCP endpoint: the Model Context Protocol over Streamable HTTP, JSON-RPC 2.0 with one JSON answer per POST
    and no session. Free, read-only tools and one prompt; see docs/mcp.md. GET and DELETE answer 405."""
    try:
        body = await _read_body(request)
    except HTTPException as exc:
        return JSONResponse(mcp_server.error(None, mcp_server.INVALID_REQUEST, exc.detail), status_code=exc.status_code)
    status, answer = mcp_server.handle(body, request.headers, MCP)
    return Response(status_code=status) if answer is None else JSONResponse(answer, status_code=status)
