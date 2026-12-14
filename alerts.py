"""Alerts in, verified verdicts out: an Alertmanager webhook (or any sender of its JSON) starts an investigation of
the team's own telemetry (connect.py), and the verdict goes to the team's Slack channel (notify.py).

One webhook call is one outage: Alertmanager groups the alerts of one incident into one call, so the group is
investigated once, keyed by its groupKey for the dedupe."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

import shield

MAX_ALERTS = 100


class AlertItem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: str = "firing"
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    startsAt: str = ""
    fingerprint: str = ""


class AlertmanagerPayload(BaseModel):
    """The Alertmanager webhook body (version 4); fields Sherlog does not use are ignored."""
    model_config = ConfigDict(extra="ignore")
    status: str = "firing"
    groupKey: str = ""
    alerts: list[AlertItem] = Field(default_factory=list, max_length=MAX_ALERTS)


@dataclass(frozen=True)
class Outage:
    key: str                 # what the dedupe claims: the group, or the firing alerts' fingerprints
    names: tuple[str, ...]   # the alert names, for the report


def outage_of(payload: AlertmanagerPayload) -> Outage | None:
    """The firing outage in one webhook call, or None when nothing in it is firing (a resolved notice)."""
    firing = [a for a in payload.alerts if a.status == "firing"]
    if not firing:
        return None
    names = tuple(sorted({a.labels.get("alertname", "alert") for a in firing}))
    basis = payload.groupKey or "|".join(sorted(a.fingerprint or repr(sorted(a.labels.items())) for a in firing))
    return Outage(key=hashlib.sha256(basis.encode()).hexdigest()[:32], names=names)


def _code(text: str) -> str:
    return f"`{text}`"


def slack_message(outage: Outage, verdict: dict | None, site: str, note: str | None = None,
                  link: str | None = None, proof: str | None = None) -> dict:
    """The verdict as a Slack message: the answer and its proof, or the hand-over and why; drafts marked as drafts."""
    title = f":rotating_light: {', '.join(outage.names)}"
    if verdict is None:
        body = f"*Sherlog could not investigate this outage.* {note or ''}".strip()
        return {"text": f"{title}: not investigated", "blocks": [_section(f"*{title}*\n{body}")]}
    causes = verdict.get("causes") or []
    top = causes[0] if causes else None
    if verdict.get("answer"):
        blast = verdict.get("blast") or {}
        explained = (f"explains {len(blast.get('explained', []))} of the {len(blast.get('abnormal', []))} abnormal "
                     "services" if blast else "")
        head = (f"*Root cause: {_code(verdict['answer'])}* · {round(100 * (top.get('confidence') or 0))}% sure · citations "
                f"checked by code{' · ' + explained if explained else ''}")
    else:
        head = f"*Handed to a person:* {verdict.get('escalation') or 'no verified answer'}."
        if top:
            head += f"\nFirst suspect: {_code(top['service'])} ({round(100 * (top.get('confidence') or 0))}% sure)."
    blocks = [_section(f"*{title}*\n{head}")] + ([_section(proof)] if proof else [])
    if verdict.get("tampering"):
        blocks.append(_section(f":warning: *Possible tampering:* {shield.warning(verdict['tampering'])}"))
    if top and top.get("reason"):
        blocks.append(_section(f"_Why:_ {top['reason']}"))
    why_not = verdict.get("why_not") or {}
    if why_not:
        blocks.append(_section("_Why not the others:_\n" + "\n".join(f"• {_code(s)}: {r}" for s, r in why_not.items())))
    if verdict.get("ticket_note"):
        blocks.append(_section(f"_Ticket note (draft):_ {verdict['ticket_note']}"))
    if verdict.get("customer_update"):
        flags = verdict.get("update_flags") or []
        warn = f"\n:warning: Check before sending: {'; '.join(flags)}." if flags else ""
        blocks.append(_section(f"_Customer update (draft for a person to send):_ {verdict['customer_update']}{warn}"))
    ask = f" · Was this right? <{link}|Tell Sherlog>" if link else ""
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"Sherlog · {site}{ask}"}]})
    summary = f"{title}: {verdict.get('answer') or 'handed to a person'}"
    return {"text": summary, "blocks": blocks}


def _section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}}  # Slack caps a section at 3000
