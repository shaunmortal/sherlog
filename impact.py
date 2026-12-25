"""Who feels it? A manager or a support lead first asks whether customers are hurting, and since when. After the
verdict, plain code reads the services customers use (those nobody in the call graph calls) and says whether their
latency or error rate is abnormal, by how much and since when, and the call path from them to the verdict's top
suspect. When they look normal overall, the next service on that path may not: the customers whose requests reach it
(1 in 10 of the shop's page views reach checkout) feel the outage, and it says so. It runs after the agent; nothing in
it reaches the model.

Every number is a reading of the telemetry: no customer counts, no money. Abnormal is the investigation's own rule
(investigate._sustained), as the blast radius uses it: no second anomaly detector."""
from __future__ import annotations

import statistics
from fractions import Fraction

import changes
import investigate
import sim

SHARE_DENOMINATOR = 10  # a call share said as "1 in 10" or "4 in 5": the shop's weights are tenths


def entries(inc: sim.Incident) -> tuple[str, ...]:
    """The services customers use: those nobody calls. None when the graph has no calls at all."""
    if not any(inc.callees.values()):
        return ()
    return tuple(s for s in inc.services if not inc.callers[s])


def _reading(inc: sim.Incident, service: str, metric: str) -> tuple[float | None, float | None]:
    """(the healthy baseline's mean, the mean over the window the agent saw), rounded as the shop reports them;
    Nones if the service does not report the metric."""
    if metric not in inc.series[service]:
        return None, None
    now = statistics.fmean(inc.series[service][metric][t] for t in investigate._window(inc))
    return round(inc.stats[(service, metric)][0], sim.DECIMALS[metric]), round(now, sim.DECIMALS[metric])


def _since(inc: sim.Incident, service: str, metrics: tuple[str, ...]) -> int | None:
    """The first tick from which one of `metrics` stayed abnormal for ALARM_SUSTAIN_TICKS ticks in a row, as the
    alarm needs, up to the last tick the agent saw."""
    run = sim.ALARM_SUSTAIN_TICKS
    return next((t for t in range(inc.baseline_end, inc.now - run + 2)
                 if investigate._sustained(inc, service, metrics, range(t, t + run))), None)


def _entry(inc: sim.Incident, service: str) -> dict:
    moved = tuple(m for m in investigate.PROPAGATING if investigate._sustained(inc, service, (m,)))
    since = _since(inc, service, moved) if moved else None
    errors, latency = _reading(inc, service, "error_rate"), _reading(inc, service, "latency_ms")
    return {"service": service, "felt": bool(moved), "abnormal": list(moved),
            "error_rate_before": errors[0], "error_rate_now": errors[1],
            "latency_before_ms": latency[0], "latency_now_ms": latency[1],
            "since_minutes_before_alarm": None if since is None else
            round((inc.alarm - since) * sim.TICK_SECONDS / 60, 2)}


def _one_in(rate: float) -> str:
    """An error rate as a person says it: "1 in 30", or "none"."""
    return "none" if rate <= 0 else f"1 in {round(1 / rate)}"


def _before_alarm(minutes: float) -> str:
    """'10 s before the alarm' under a minute, else as What changed says it: '4 min before the alarm'."""
    return f"{round(minutes * 60)} s before the alarm" if 0 < minutes < 1 else changes.when(round(minutes, 1))


def _how(e: dict) -> str:
    """How a service that is abnormal fails or slows, and since when, in plain words."""
    said = []
    if "error_rate" in e["abnormal"]:
        now = e["error_rate_now"]
        fail = "nearly every request fails" if round(1 / now) < 2 else f"about {_one_in(now)} requests fail"
        said.append(f"{fail} (was {_one_in(e['error_rate_before'])})")
    if "latency_ms" in e["abnormal"]:
        before, now = e["latency_before_ms"], e["latency_now_ms"]
        said.append(f"requests are {now / before:.1f}× slower ({before:.0f} ms → {now:.0f} ms)")
    m = e["since_minutes_before_alarm"]
    since = "" if m is None else f", since {'the alarm' if m == 0 else _before_alarm(m)}"
    return " and ".join(said) + since


def _clause(inc: sim.Incident, e: dict) -> str:
    """One service customers use: how it fails or slows, or that it is normal."""
    if e["felt"]:
        return f"on {e['service']}, {_how(e)}"
    reported = [m for m in investigate.PROPAGATING if m in inc.series[e["service"]]]
    return f"{e['service']}'s {changes._words(reported)} {'is' if len(reported) == 1 else 'are'} normal"


def _share_words(share: float | None, hop: str) -> str:
    if share is None:
        return ""
    if share >= 1:
        return f" Every page view goes through {hop}."
    part = Fraction(share).limit_denominator(SHARE_DENOMINATOR)
    return f" {part.numerator} in {part.denominator} page views go through {hop}."


def _path(inc: sim.Incident, starts: tuple[str, ...], suspect: str | None) -> tuple[list[str], float | None, str]:
    """(the call path from a service customers use to the suspect, the share of its requests that take the first
    hop when the graph has weights, the path in plain words)."""
    if suspect not in inc.services:
        return [], None, ""
    if suspect in starts:
        return [suspect], None, f"The top suspect, {suspect}, is itself a service customers use."
    for start in starts:
        between = investigate._path_to(inc, start, suspect)
        if between is not None:
            path = [start, *between, suspect]
            # only the shop's graph has weights, and its one entry service, frontend, renders the pages
            share = sim.CALLS[start][path[1]] if inc.calls is None else None
            return path, share, f"Path: {' → '.join(path)}.{_share_words(share, path[1])}"
    return [], None, (f"{suspect} is on no call path from {', '.join(starts)}, so customers do not reach it through "
                      "the call graph.")


def event(inc: sim.Incident, verdict: dict) -> dict | None:
    """The console's "Who feels it?" event, sent after the verdict. None when there is nothing to read: no alarm, no
    call graph, or no service customers use reports its latency or error rate."""
    starts = tuple(s for s in entries(inc) if any(m in inc.series[s] for m in investigate.PROPAGATING))
    if inc.alarm is None or not starts:
        return None
    rows = [_entry(inc, s) for s in starts]
    felt = any(e["felt"] for e in rows)
    causes = verdict.get("causes") or []
    path, share, path_note = _path(inc, starts, causes[0].get("service") if causes else None)
    # the next service on the path, when only it is slow or failing: the customers whose requests reach it feel the
    # outage though the service they use looks normal overall (1 in 10 page views reach the shop's checkout)
    hop = _entry(inc, path[1]) if not felt and len(path) > 1 else None
    hop = hop if hop and hop["felt"] else None
    lead = ("Customers feel it: " if felt else "Most customers do not feel it yet: " if hop else
            "Customers do not feel it yet: ")
    tail = f"; those who reach {hop['service']} do, where {_how(hop)}" if hop else ""
    return {"type": "impact", "felt": felt, "entries": rows, "hop": hop, "path": path, "share": share,
            "summary": lead + "; ".join(_clause(inc, e) for e in rows) + tail + ".", "path_note": path_note}


def text(ev: dict) -> str:
    """The event as one line, for Slack and the incident page."""
    return f"{ev['summary']} {ev.get('path_note') or ''}".strip()
