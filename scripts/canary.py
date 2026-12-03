"""A daily end-to-end check of the paths a person actually uses, which the uptime check cannot see: a real
investigation (it fails when the Claude API key or its credit fails), one read straight from the demo monitoring
store (as a new Jira incident starts one) with its fix check, and a real drill in the lab (it fails when the sandbox fails). Standard library only; exits non-zero with the reason, so the workflow run fails and the repo alerts.

    python3 -I scripts/canary.py [--site https://sherlog-jade.vercel.app] [--skip-drill]

It calls the public API as any visitor does, so it counts toward the per-visitor live-run limit, and it costs about
one cent a day (the sample on Claude Haiku 5.5, one drill and its sandbox).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

POLL_S = 2.0
GIVE_UP_S = 7 * 60  # a lab's sandbox stops itself after about 4.5 minutes
SAMPLE = "/static/samples/checkout-outage.json"
SAMPLE_CAUSE = "cache"
DRILL = {"service": "payments", "fault": "latency"}


class CanaryFailed(Exception):
    pass


def call(site: str, method: str, path: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(site + path, data=data, method=method,
                                     headers={"content-type": "application/json", "user-agent": "sherlog-canary"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read() or b"null")
    except urllib.error.HTTPError as err:
        raise CanaryFailed(f"{method} {path} answered {err.code}: {err.read()[:300].decode(errors='replace')}") from err


def poll_until(read, start: int, stop) -> tuple[int, list[dict]]:
    """Read events from `start` until one satisfies `stop`; an error event fails the canary with its reason."""
    seen, deadline, nxt = [], time.monotonic() + GIVE_UP_S, start
    while True:
        got = read(nxt)
        for event in got["events"]:
            if event.get("type") == "error":
                raise CanaryFailed(f"Sherlog reported an error: {event.get('message')}")
            seen.append(event)
            if stop(event):
                return got["next"], seen
        nxt = got["next"]
        if time.monotonic() > deadline:
            raise CanaryFailed("gave up waiting for Sherlog")
        time.sleep(POLL_S)


def q(**params) -> str:
    return urllib.parse.urlencode({k: str(v) for k, v in params.items()})


def is_phase(phase: str):
    return lambda e: e.get("type") == "lab" and e.get("phase") == phase


def check_sample(site: str) -> str:
    """The sample outage through the job API, as the Jira app's one-click button runs it."""
    incident = call(site, "GET", SAMPLE)
    job = call(site, "POST", "/api/jobs/investigate", {"incident": incident, "model": "auto"})["job"]
    _, events = poll_until(lambda n: call(site, "GET", f"/api/jobs/events?{q(job=job, start=n)}"), 0,
                           lambda e: e.get("type") == "agent_end")
    verdict = next((e for e in events if e.get("type") == "verdict"), None)
    if verdict is None:
        raise CanaryFailed("the sample investigation ended without a verdict")
    top = (verdict.get("causes") or [{}])[0].get("service")
    if top != SAMPLE_CAUSE:
        raise CanaryFailed(f"the sample's first suspect was {top}, expected {SAMPLE_CAUSE}")
    return f"sample: {verdict.get('answer') or 'handed over'}, first suspect {top}"


def check_monitoring(site: str) -> str:
    """An investigation straight from Sherlog's demo monitoring store, as a new Jira incident starts one. It checks
    the path, not the answer: the agent's verdict against the demo's truth is printed, never a failure."""
    started = call(site, "POST", "/api/jobs/investigate-source",
                   {"source": {"url": f"{site}/demo/prometheus"}, "model": "auto"})
    _, events = poll_until(lambda n: call(site, "GET", f"/api/jobs/events?{q(job=started['job'], start=n)}"), 0,
                           lambda e: e.get("type") == "agent_end")
    verdict = next((e for e in events if e.get("type") == "verdict"), None)
    if verdict is None:
        raise CanaryFailed("the monitoring investigation ended without a verdict")
    top = (verdict.get("causes") or [{}])[0].get("service")
    truth = call(site, "GET", f"/demo/prometheus/truth?{q(at=started['end'])}")
    # rolling back what the demo really broke must stop its outage, whatever the agent answered: no AI in this check
    fix = call(site, "POST", "/api/sources/verify-fix",
               {"source": {"url": f"{site}/demo/prometheus"}, "end": started["end"], "rolled_back": truth["root"]})
    if not fix.get("cleared"):
        raise CanaryFailed(f"the fix check says rolling back {truth['root']}, the demo's own cause, did not stop it")
    return (f"monitoring: first suspect {top}, the demo broke {truth.get('root')} ({truth.get('fault')}); "
            "the fix check clears it")


def check_drill(site: str) -> str:
    """One real drill: break a service in the lab, investigate, roll the answer back, and check the rollback."""
    lab = call(site, "POST", "/api/chaos", {**DRILL, "model": "auto"})["lab"]
    events = lambda n: call(site, "GET", f"/api/chaos/events?{q(lab=lab, start=n)}")  # noqa: E731
    recorded, _ = poll_until(events, 0, is_phase("window"))
    if not call(site, "POST", "/api/chaos/investigate", {"lab": lab}).get("polling"):
        raise CanaryFailed("the server streamed the investigation instead of letting it be polled (no shared state)")
    _, agent = poll_until(lambda n: call(site, "GET", f"/api/chaos/agent?{q(lab=lab, start=n)}"), 0,
                          lambda e: e.get("type") == "agent_end")
    if not any(is_phase("rolling_back")(e) for e in agent):
        raise CanaryFailed("the drill's investigation named no suspect to roll back")
    poll_until(events, recorded, is_phase("after_done"))
    judged = call(site, "POST", "/api/chaos/judge", {"lab": lab})["events"]
    failed = next((e for e in judged if e.get("type") == "error"), None)
    if failed:
        raise CanaryFailed(f"judging the drill failed: {failed.get('message')}")
    rollback = next((e for e in judged if e.get("type") == "real_rollback"), {})
    if rollback.get("service") == DRILL["service"] and not rollback.get("proves"):
        raise CanaryFailed(f"rolling back {DRILL['service']} did not stop the outage it caused")
    return f"drill: rolled back {rollback.get('service')}, outage stopped: {bool(rollback.get('proves'))}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site", default="https://sherlog-jade.vercel.app")
    parser.add_argument("--skip-drill", action="store_true", help="only the sample investigation")
    args = parser.parse_args()
    failed = False
    for check in [check_sample, check_monitoring] + ([] if args.skip_drill else [check_drill]):
        try:
            print(check(args.site.rstrip("/")), flush=True)
        except (CanaryFailed, OSError, KeyError, ValueError) as err:
            print(f"::error title=Canary failed::{check.__name__}: {err}", flush=True)
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
