"""Did the fix work? After a team rolls back Sherlog's answer, read the store again: each reading's last minute
against the incident's own healthy baseline (its first BASELINE_TICKS, before anything broke). A reading still
EVIDENCE_Z above that baseline means the outage goes on. For the simulator there is no "now" to read, so its
proof is the replay the lab already uses: investigate.rollback_check."""
from __future__ import annotations

import statistics

import investigate
import sim

RECENT_TICKS = 12  # the last minute of readings, at 5 s a tick


def has_baseline(inc: sim.Incident) -> bool:
    """Whether the incident's own last minute is abnormal against its first minutes. If not, the outage was already
    in those minutes (or had ended), and they are no healthy baseline to judge a fix by."""
    return bool(still_abnormal(inc, inc))


def still_abnormal(before: sim.Incident, after: sim.Incident) -> list[str]:
    """'service metric' for every reading whose last minute in `after` is still far above its healthy baseline in
    `before`, the incident that was investigated, or that `after` no longer reports (a fix nobody can see is not
    cleared). An empty list: everything is back to normal."""
    out = []
    for service in before.services:
        for metric in before.measured[service]:
            if metric not in after.measured.get(service, ()):
                out.append(f"{service} {metric} (no data now)")
                continue
            mean, std = before.stats[(service, metric)]
            recent = after.series[service][metric][-RECENT_TICKS:]
            if (statistics.fmean(recent) - mean) / std >= investigate.EVIDENCE_Z:
                out.append(f"{service} {metric}")
    return out


REQUESTS = investigate.PROPAGATING  # a service's request readings: what its callers feel
RESOURCES = ("cpu", "memory", "cpu_pct", "memory_mb")  # what may still be up when the symptoms stopped


def symptoms_stopped(before: sim.Incident, still: list[str], service: str) -> bool:
    """Whether the outage's symptoms stopped though readings are `still` abnormal after rolling back `service`: the
    incident's own last minute had a latency or error rate abnormal; `service` is read and none of its readings is still
    abnormal; and every reading still abnormal is the CPU or memory of another service that reports its latency or error
    rate, neither abnormal in the incident's last minute: it slows nobody down (a batch job, a cache warm-up). Said as
    such, never a clear. The Jira app's symptomsStopped, measured there in eval/fixcheck.mjs."""
    if not still or service not in before.measured:
        return False
    hurt = {r.split()[0] for r in still_abnormal(before, before) if r.split()[1] in REQUESTS}
    return bool(hurt) and all(
        len(parts := r.split()) == 2 and parts[0] != service and parts[1] in RESOURCES and parts[0] not in hurt
        and any(m in REQUESTS for m in before.measured[parts[0]])
        for r in still)
