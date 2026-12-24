"""What changed? An on-call engineer's first question in an outage is whether the last deploy broke it. After the
verdict, plain code lists the recent deploys and says of each, from the evidence, whether it is the one to roll back,
is cleared, or is still open for a person to look at. It runs after the agent; nothing in it reaches the model.

The evidence is the investigation's own: the alarm, the readings the agent saw (investigate._sustained, _abnormal,
_harms_callers) and the verdict's top suspect with its citation check. No second anomaly detector."""
from __future__ import annotations

import investigate
import sim

# a deploy this soon after the outage's first abnormal reading may still have started it: a store's readings are
# filled in between scrapes, so the start can fall a little before its cause (the Jira app's SLACK_SECONDS)
SLACK_TICKS = 60 // sim.TICK_SECONDS
WORDS = {"latency_ms": "latency", "error_rate": "error rate", "cpu_pct": "CPU", "memory_mb": "memory"}
AFTER = "it went out after the outage began, so it cannot have started it"
# each status as the console's badge says it
STATUS_WORDS = {"rollback": "roll back", "open": "open", "cleared": "cleared", "after": "after it began"}


def when(minutes: float) -> str:
    """When a deploy went out, against the alarm, as the console says it: '4 min before the alarm'."""
    return f"{minutes:g} min before the alarm" if minutes >= 0 else f"{-minutes:g} min after the alarm"


def began(inc: sim.Incident) -> int | None:
    """The tick the outage began: the first of the readings that set off the alarm. None when no alarm fired."""
    return None if inc.alarm is None else inc.alarm - (sim.ALARM_SUSTAIN_TICKS - 1)


def _words(metrics: list[str]) -> str:
    """Metric names as a person says them: 'latency and error rate'."""
    return " and ".join(WORDS.get(m, m) for m in metrics)


def _to_roll_back(deploys: tuple[sim.Deploy, ...], top: dict | None, start: int) -> sim.Deploy | None:
    """The deploy to roll back: the top suspect's newest from before the outage began, if its citations passed."""
    if not top or not top.get("verified"):
        return None
    before = [d for d in deploys if d.service == top.get("service") and d.tick <= start + SLACK_TICKS]
    return max(before, key=lambda d: d.tick, default=None)


def _rollback_reason(deploy: sim.Deploy, deploys: tuple[sim.Deploy, ...]) -> str:
    older = [d for d in deploys if d.service == deploy.service and d.tick < deploy.tick]
    to = max(older, key=lambda d: d.tick).version if older else f"the version before {deploy.version}"
    return f"Sherlog's top suspect is {deploy.service} and its citations passed the check: roll this back to {to}"


def _from_readings(inc: sim.Incident, service: str, top: dict | None) -> tuple[str, str]:
    """What the readings say of a deployed service the verdict does not ask to roll back: open or cleared."""
    moved = [m for m in inc.measured[service]
             if m in investigate._abnormal(inc, service) or investigate._sustained(inc, service, (m,))]
    hurt = [m for m in moved if m in investigate.PROPAGATING]
    if hurt or investigate._harms_callers(inc, service):
        shown = hurt or moved  # harming callers by its CPU or memory alone: the research variant RESOURCE_CAUSES
        verb = "is" if len(shown) == 1 else "are"
        return "open", f"its {_words(shown)} {verb} abnormal{_explained(inc, service, top)}; a person should look"
    if not moved:
        return "cleared", "it stayed normal through the outage"
    if not any(m in investigate.PROPAGATING for m in inc.measured[service]):
        return "open", (f"only its {_words(moved)} moved, and it reports no latency or error rate to show whether its "
                        "callers felt it; a person should look")
    return "cleared", (f"only its {_words(moved)} moved; its own latency and error rate stayed normal, so it slowed "
                       "none of its callers")


def _explained(inc: sim.Incident, service: str, top: dict | None) -> str:
    """Whether the verdict's checked top suspect can account for this service's trouble: only if it calls it."""
    suspect = top.get("service") if top and top.get("verified") else None
    if suspect not in inc.services:
        return ""
    path = investigate._path_to(inc, service, suspect)
    if path is None:
        return f", which {suspect} cannot explain: it does not call it"
    return f", which can come from {suspect}: it calls it{' through ' + ', '.join(path) if path else ''}"


def _status(inc: sim.Incident, deploy: sim.Deploy, deploys: tuple[sim.Deploy, ...], top: dict | None,
            start: int, rollback: sim.Deploy | None) -> tuple[str, str]:
    if deploy.tick > start + SLACK_TICKS:
        return "after", AFTER
    if deploy == rollback:
        return "rollback", _rollback_reason(deploy, deploys)
    if rollback and deploy.service == rollback.service:
        return "open", (f"an older deploy of {deploy.service}: roll back the newer one first, and look here if the "
                        "outage goes on")
    return _from_readings(inc, deploy.service, top)


def check(inc: sim.Incident, deploys: tuple[sim.Deploy, ...], top: dict | None) -> list[dict]:
    """One row per deploy, newest first, each with a status and the reason in plain words:
    - after: it went out after the outage began, so it cannot have started it;
    - rollback: the newest deploy of the verdict's top suspect, whose citations passed the check;
    - open: the service is slow or failing itself (or nothing shows whether its callers felt it): a person should look;
    - cleared: it stayed normal, or only its CPU or memory moved and it slowed none of its callers.
    `top` is the verdict's first suspect as build_verdict gives it ({"service", "verified", ...}), or None.
    No alarm, no outage to explain: an empty list."""
    start = began(inc)
    if start is None:
        return []
    rollback = _to_roll_back(deploys, top, start)
    newest = sorted(deploys, key=lambda d: d.tick, reverse=True)
    return [_row(inc, d, i == 0, *_status(inc, d, deploys, top, start, rollback)) for i, d in enumerate(newest)]


def _row(inc: sim.Incident, deploy: sim.Deploy, latest: bool, status: str, reason: str) -> dict:
    return {"service": deploy.service, "version": deploy.version, "tick": deploy.tick,
            "minutes_before_alarm": round((inc.alarm - deploy.tick) * sim.TICK_SECONDS / 60, 1),
            "latest": latest, "status": status, "reason": reason}


def event(inc: sim.Incident, deploys: tuple[sim.Deploy, ...], verdict: dict) -> dict:
    """The console's "What changed?" event, sent after the verdict."""
    causes = verdict.get("causes") or []
    return {"type": "changes", "alarm": inc.alarm, "began": began(inc),
            "deploys": check(inc, deploys, causes[0] if causes else None)}
