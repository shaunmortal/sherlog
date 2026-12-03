"""The live chaos lab: break the real eight-service system (testbed/) inside a Vercel Sandbox, let the agent
investigate the recorded window, then roll its answer back for real and watch whether the outage stops.

The sandbox runs testbed/chaos.py: stdlib and the testbed only, never the app or a key. It appends every reading
to an events file. The server never holds a long stream open (on the Python runtime a stream of a minute or more
stalls), so a run is four short steps, each its own request:

1. start: create the sandbox and start the system; the browser gets a signed lab token.
2. events: the browser polls for new lines; each is mapped to a console event (lab_tick, lab_after, ...).
3. investigate: once the window is recorded, the agent runs on it (a stream as short as a normal live run), and
   its answer is sent to the sandbox as a rollback.
4. judge: once the rollback's readings are in, testbed.outage.rollback_decision (the rule docs/real-system.md
   uses) says whether the outage stopped; the truth is revealed and the sandbox destroyed.

Time runs 10x fast (0.5 s ticks), so a run takes about two minutes.
"""
from __future__ import annotations

import base64
import dataclasses
import hashlib
import hmac
import io
import json
import os
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Protocol

import sim
from testbed import outage as plan_

ROOT = Path(__file__).resolve().parent
SANDBOX_FILES = ("testbed/__init__.py", "testbed/bed.py", "testbed/chaos.py", "testbed/load.py",
                 "testbed/service.py", "testbed/system.py")
SANDBOX_DIR = "/vercel/sandbox/sherlog"
SANDBOX_STATE = "/tmp/sherlog"  # events, control and the verdict live here inside the sandbox
SANDBOX_SECONDS = 280           # the sandbox's own limit: it stops even if nobody comes back for it
SANDBOX_VCPUS = 4               # eight services, a load generator and a CPU fault need more than the default 2
TICK_SECONDS = 0.5              # 10x real time: a 10-minute window in 60 s
WAIT_SECONDS = 150              # how long the system keeps running while the agent investigates
TOKEN_SECONDS = 600             # a lab token outlives its sandbox, never a day
WRITE_FILE = ("import os, sys; tmp = sys.argv[2] + '.tmp'; open(tmp, 'w').write(sys.argv[1]); "
              "os.replace(tmp, sys.argv[2])")  # atomic, so chaos.py never reads half an instruction

Investigator = Callable[[sim.Incident], Iterator[dict]]


class Backend(Protocol):
    """Where a lab's system runs. Labs are named by id; every call is short."""
    def start(self, service: str, fault: str, decoy: dict | None = None) -> str: ...
    def read(self, lab: str, start: int) -> list[str]: ...
    def send(self, lab: str, instruction: dict) -> None: ...
    def put(self, lab: str, name: str, text: str) -> None: ...
    def get(self, lab: str, name: str) -> str | None: ...
    def claim(self, lab: str, name: str) -> bool: ...
    def destroy(self, lab: str) -> None: ...


DECOY_LEVELS = {"cpu": 0.85, "memory": 50.0}  # a batch job's share of a core; a cache warm-up's MB (testbed.outage)


def chaos_args(service: str, fault: str, state: str, tick_seconds: float = TICK_SECONDS,
               decoy: dict | None = None) -> list[str]:
    args = ["-u", "-m", "testbed.chaos", service, fault, "--tick-seconds", str(tick_seconds),
            "--control", f"{state}/control.json", "--events", f"{state}/events.jsonl", "--wait", str(WAIT_SECONDS)]
    if decoy:
        args += ["--decoy", decoy["service"], "--decoy-kind", decoy["kind"],
                 "--decoy-level", str(DECOY_LEVELS[decoy["kind"]])]
    return args


class LocalBackend:
    """The system as local processes, for development (SHERLOG_CHAOS_LAB=local) and trying the lab without a
    Vercel project. Labs live in this process's memory, so it serves one server process only."""

    def __init__(self, tick_seconds: float = TICK_SECONDS, **chaos: str):
        self.tick_seconds, self.chaos, self.labs = tick_seconds, chaos, {}

    def start(self, service: str, fault: str, decoy: dict | None = None) -> str:
        state = Path(tempfile.mkdtemp(prefix="sherlog-lab-"))
        extra = [f"--{k.replace('_', '-')}={v}" for k, v in self.chaos.items()]
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC")}
        proc = subprocess.Popen([sys.executable, *chaos_args(service, fault, str(state), self.tick_seconds, decoy),
                                 *extra],
                                cwd=ROOT, stdout=subprocess.DEVNULL, env=env)
        self.labs = {**self.labs, state.name: (proc, state)}
        return state.name

    def _state(self, lab: str) -> Path:
        return self.labs[lab][1]

    def read(self, lab: str, start: int) -> list[str]:
        path = self._state(lab) / "events.jsonl"
        return path.read_text().splitlines()[start:] if path.exists() else []

    def send(self, lab: str, instruction: dict) -> None:
        self.put(lab, "control.json", json.dumps(instruction))

    def put(self, lab: str, name: str, text: str) -> None:
        tmp = self._state(lab) / f"{name}.tmp"
        tmp.write_text(text)
        tmp.replace(self._state(lab) / name)

    def get(self, lab: str, name: str) -> str | None:
        path = self._state(lab) / name
        return path.read_text() if path.exists() else None

    def claim(self, lab: str, name: str) -> bool:
        try:
            (self._state(lab) / name).mkdir()
            return True
        except FileExistsError:
            return False

    def destroy(self, lab: str) -> None:
        proc, _ = self.labs[lab]
        if proc.poll() is None:
            self.send(lab, {"stop": True})
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def sandbox_bundle() -> bytes:
    """The files the sandbox needs, as a gzipped tar."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in SANDBOX_FILES:
            tar.add(ROOT / name, arcname=name)
    return buf.getvalue()


class SandboxBackend:
    """The system in a fresh Vercel Sandbox per lab, named by the sandbox's own name. Credentials come from the
    Vercel OIDC token. A sandbox nobody comes back for stops at its own time limit."""

    @staticmethod
    def _sdk():
        from vercel.sandbox import SandboxResources, sync  # only the live lab needs the SDK
        return SandboxResources, sync

    @staticmethod
    def _run(box, command: str, args: list[str], **kw):
        done = box.run_command(command, args, capture_output=True, **kw)
        if done.returncode != 0:
            raise RuntimeError(f"sandbox: {command} failed ({done.returncode})")
        return done

    def start(self, service: str, fault: str, decoy: dict | None = None) -> str:
        resources, sync = self._sdk()
        box = sync.create_sandbox(execution_time_limit=SANDBOX_SECONDS, persistent=False,
                                  resources=resources(vcpus=SANDBOX_VCPUS))
        try:
            self._run(box, "mkdir", ["-p", SANDBOX_DIR, SANDBOX_STATE])
            self._run(box, "tar", ["-xzf", "-", "-C", SANDBOX_DIR], input=sandbox_bundle())
            self._run(box, "uv", ["pip", "install", "--system", "--quiet", "psutil"])
            # its output goes to a file inside the sandbox: piped back here, nobody reads it, the pipe fills, and
            # every later SDK call on this instance stalls behind it
            run = shlex.join(["python3", *chaos_args(service, fault, SANDBOX_STATE, decoy=decoy)])
            box.create_command("sh", ["-c", f"exec {run} > {SANDBOX_STATE}/stdout.log 2>&1"], cwd=SANDBOX_DIR)
        except BaseException:
            box.destroy()
            raise
        return box.name

    def _box(self, lab: str):
        return self._sdk()[1].get_sandbox(name=lab)

    def read(self, lab: str, start: int) -> list[str]:
        done = self._box(lab).run_command("tail", ["-n", f"+{start + 1}", f"{SANDBOX_STATE}/events.jsonl"],
                                          capture_output=True)
        text = done.stdout.decode() if isinstance(done.stdout, bytes) else (done.stdout or "")
        return text.splitlines() if done.returncode == 0 else []

    def send(self, lab: str, instruction: dict) -> None:
        self.put(lab, "control.json", json.dumps(instruction))

    def put(self, lab: str, name: str, text: str) -> None:
        self._run(self._box(lab), "python3", ["-c", WRITE_FILE, text, f"{SANDBOX_STATE}/{name}"])

    def get(self, lab: str, name: str) -> str | None:
        done = self._box(lab).run_command("cat", [f"{SANDBOX_STATE}/{name}"], capture_output=True)
        if done.returncode != 0:
            return None
        return done.stdout.decode() if isinstance(done.stdout, bytes) else done.stdout

    def claim(self, lab: str, name: str) -> bool:
        return self._box(lab).run_command("mkdir", [f"{SANDBOX_STATE}/{name}"], capture_output=True).returncode == 0

    def destroy(self, lab: str) -> None:
        self._box(lab).destroy()


# --- lab tokens: the browser holds the lab, signed, so no server keeps state between steps ---------------------

def sign(claims: dict, secret: bytes, now: float | None = None) -> str:
    body = base64.urlsafe_b64encode(json.dumps({**claims, "exp": (now or time.time()) + TOKEN_SECONDS},
                                               separators=(",", ":")).encode()).decode()
    return f"{body}.{hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()}"


def verify(token: str, secret: bytes, now: float | None = None) -> dict | None:
    """The token's claims, or None if it was not signed with `secret`, is malformed, or has expired."""
    body, _, sig = (token or "").partition(".")
    if not hmac.compare_digest(hmac.new(secret, body.encode(), hashlib.sha256).hexdigest(), sig):
        return None
    try:
        claims = json.loads(base64.urlsafe_b64decode(body.encode()))
    except ValueError:
        return None
    return claims if claims.get("exp", 0) > (now or time.time()) else None


# --- the four steps --------------------------------------------------------------------------------------------

def _parse(lines: list[str]) -> list[dict]:
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:  # a line the sandbox is still writing: the next poll gets it whole
            break
    return out


def console_events(raw: list[dict]) -> list[dict]:
    """The sandbox's lines as the console's events; readings taken while the agent works are left out."""
    out = []
    for ev in raw:
        kind = ev.get("type")
        if kind == "up":
            out.append({"type": "lab", "phase": "up"})
        elif kind == "tick":
            out.append({"type": "lab_tick", "k": ev["k"], "sample": ev["sample"]})
        elif kind == "window":
            out.append({"type": "lab", "phase": "window"})
        elif kind == "after":
            out.append({"type": "lab_after", "k": ev["k"], "sample": ev["sample"]})
        elif kind == "after_done":
            out.append({"type": "lab", "phase": "after_done", "service": ev["service"]})
        elif kind == "refused":
            out.append({"type": "error", "message": f"The real system has no service {ev['service']!r} to roll back."})
        elif kind == "stopped":
            out.append({"type": "lab", "phase": "stopped"})
    return out


def poll(backend: Backend, lab: str, start: int) -> dict:
    """New events since line `start`, and where the next poll starts."""
    raw = _parse(backend.read(lab, max(0, start)))
    return {"events": console_events(raw), "next": max(0, start) + len(raw)}


def recorded(raw: list[dict]) -> tuple[dict, sim.Incident] | None:
    """The recorded window as a sherlog-incident/1 document and its incident, once the window is over."""
    window = next((e for e in raw if e["type"] == "window"), None)
    if window is None:
        return None
    samples = [e["sample"] for e in raw if e["type"] == "tick"]
    doc, _ = plan_.to_document(samples, [tuple(line) for line in window["logs"]], window["start"],
                               window["tick_seconds"])
    # the lab's services measure their own latency and errors, so the agent may weigh harm over size
    return doc, dataclasses.replace(plan_.incident(doc), self_measured=True)


def _suspect(verdict: dict | None) -> str | None:
    """What gets rolled back: the answer, or, when the agent handed over, its first suspect."""
    if not verdict:
        return None
    causes = verdict.get("causes") or []
    return verdict.get("answer") or (causes[0]["service"] if causes else None)


def investigate(backend: Backend, lab: str, investigator: Investigator) -> Iterator[dict]:
    """The agent on the recorded window, once per lab, then its answer rolled back on the running system."""
    window = recorded(_parse(backend.read(lab, 0)))
    if window is None:
        yield {"type": "error", "message": "The real system is still recording. Try again in a few seconds."}
        return
    if not backend.claim(lab, "investigated"):
        yield {"type": "error", "message": "This run was already investigated."}
        return
    doc, inc = window
    yield {"type": "lab", "phase": "recorded", "alarm": inc.alarm}
    if inc.alarm is None:
        yield {"type": "error", "message": "No alarm fired on the real system this time. Try another fault."}
        return
    verdict = None
    try:
        for ev in investigator(inc):
            verdict = ev if ev["type"] == "verdict" else verdict
            yield ev
    except Exception as exc:  # the run ends with a reason, never a hang
        yield {"type": "error", "message": f"{type(exc).__name__}: {exc}"}
    target = _suspect(verdict)
    backend.put(lab, "verdict.json", json.dumps({"target": target, "answer": (verdict or {}).get("answer"),
                                                "verdict": verdict}))
    if target is None:
        yield {"type": "lab", "phase": "no_suspect"}
        return
    backend.send(lab, {"rollback": target})
    yield {"type": "lab", "phase": "rolling_back", "service": target}


def judge(backend: Backend, lab: str, service: str, fault: str, decoy: str | None = None) -> list[dict]:
    """Did the real rollback stop the outage? Then the truth; the lab is destroyed either way once it is done."""
    raw = _parse(backend.read(lab, 0))
    saved = json.loads(backend.get(lab, "verdict.json") or "null")
    if saved is None or not any(e["type"] == "after_done" for e in raw):
        return [{"type": "error", "message": "The rollback is still being watched. Try again in a few seconds."}]
    doc, inc = recorded(raw)
    series, _ = plan_.series_of([e["sample"] for e in raw if e["type"] == "after"])
    target, answer = saved["target"], saved["answer"]
    baseline = sim.zscore_ranking(inc)[:3]  # the console's no-AI row, as for a simulated outage
    backend.destroy(lab)
    return [{"type": "real_rollback", "service": target, **plan_.rollback_decision(doc, series)},
            {"type": "truth", "root": service, "fault": fault, "decoy": decoy, "ai_answer": answer,
             "ai_top1": answer == service, "rolled_back": target, "baseline": baseline,
             "baseline_top1": baseline[:1] == [service], "real_system": True}]
