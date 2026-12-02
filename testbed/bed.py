"""The real system's machinery: eight service processes and a load generator on their own ports, read once a
tick. Stdlib and testbed.system only (psutil for CPU and memory), so it runs anywhere the services run: on this
machine for testbed.run, and inside a Vercel Sandbox for testbed.chaos."""
from __future__ import annotations

import http.client
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from testbed.system import HOST, SERVICES, port

ROOT = Path(__file__).resolve().parent.parent
WARMUP_S = 30
START_TIMEOUT_S = 20
HTTP_TIMEOUT_S = 2.0
CONTROL_TRIES = 3
STOP_TIMEOUT_S = 5
LOAD_RPS = 20
MB = 2**20

Reading = dict[str, float | None]   # metric -> value; None: no request finished in the tick, or no scrape


class Clock:
    """Ticks of `seconds` from the start of the window; each collected reading closes one tick."""

    def __init__(self, seconds: float):
        self.seconds, self.wall, self.start, self.ticks = seconds, time.time(), time.monotonic(), 0

    def wait(self) -> None:
        self.ticks += 1
        time.sleep(max(0.0, self.start + self.ticks * self.seconds - time.monotonic()))


def signal_group(p: subprocess.Popen, sig: int) -> None:
    """Signal the process group `p` leads, a decoy's batch job included: `p` was started with
    start_new_session, so the group's id is its pid. A process that has exited is left alone, since once reaped
    its pid may belong to someone else; macOS refuses (EPERM) to signal a group whose leader exited but is not
    yet reaped, so that case is reaped here instead."""
    if p.poll() is not None:
        return
    try:
        os.killpg(p.pid, sig)
    except (ProcessLookupError, PermissionError):
        p.poll()


class Bed:
    """One copy of the system on its own ports: eight service processes and a load generator."""

    def __init__(self, index: int, work: Path):
        self.index, self.dir = index, work / f"bed{index}"
        self.procs: dict[str, subprocess.Popen] = {}
        self.pool = ThreadPoolExecutor(len(SERVICES))
        self.last: dict[str, dict] = {}            # service -> its last /_stats answer
        self.cpu: dict[str, dict[int, float]] = {}  # service -> {pid: CPU seconds} at the last reading
        self.at: float | None = None

    def start(self) -> None:
        self.stop()
        shutil.rmtree(self.dir, ignore_errors=True)
        self.dir.mkdir(parents=True)
        out = (self.dir / "processes.out").open("a")
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC")}  # services need no key
        spawn = lambda *args: subprocess.Popen([sys.executable, "-m", *args], cwd=ROOT, stdout=out,  # noqa: E731
                                               stderr=subprocess.STDOUT, start_new_session=True, env=env)
        self.procs = {s: spawn("testbed.service", s, "--bed", str(self.index), "--dir", str(self.dir))
                      for s in SERVICES}
        deadline = time.monotonic() + START_TIMEOUT_S
        while any(self._http(s, "GET", "/_stats") is None for s in SERVICES):
            if time.monotonic() > deadline or any(p.poll() is not None for p in self.procs.values()):
                raise RuntimeError(f"bed {self.index}: services did not start; see {self.dir / 'processes.out'}")
            time.sleep(0.2)
        self.procs["load"] = spawn("testbed.load", "--bed", str(self.index), "--rps", str(LOAD_RPS))
        self.last, self.cpu, self.at = {}, {}, None

    def stop(self) -> None:
        procs = list(self.procs.values())  # a copy: the signal handler may stop a bed while its thread does too
        for p in procs:
            signal_group(p, signal.SIGTERM)
        for p in procs:
            try:
                p.wait(STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                signal_group(p, signal.SIGKILL)
                p.wait()
        self.procs = {}

    def _http(self, service: str, method: str, path: str, body: dict | None = None) -> dict | None:
        conn = http.client.HTTPConnection(HOST, port(self.index, service), timeout=HTTP_TIMEOUT_S)
        try:
            data = json.dumps(body).encode() if body is not None else None
            conn.request(method, path, data, {"Content-Length": str(len(data or b""))})
            return json.loads(conn.getresponse().read())
        except (OSError, http.client.HTTPException, ValueError):
            return None
        finally:
            conn.close()

    def control(self, service: str, **body) -> dict:
        for _ in range(CONTROL_TRIES):
            answer = self._http(service, "POST", "/_control", body)
            if answer is not None:
                return answer
        raise RuntimeError(f"bed {self.index}: {service} did not take {body}")

    def _usage(self, service: str) -> tuple[float, float]:
        """CPU seconds the service's process tree used since the last reading, and its resident memory in MB:
        what a container's metrics count, a decoy's batch job included."""
        import psutil  # the testbed's only extra dependency; imported here so the tests need not install it

        root = psutil.Process(self.procs[service].pid)
        seen, now, rss = self.cpu.get(service, {}), {}, 0
        for p in [root, *root.children(recursive=True)]:
            try:
                times = p.cpu_times()
                rss += p.memory_info().rss
            except psutil.Error:  # a child that just exited
                continue
            now[p.pid] = times.user + times.system
        self.cpu[service] = now
        return sum(t - seen.get(pid, 0.0) for pid, t in now.items()), rss / MB

    def _reading(self, service: str, stats: dict | None, seconds: float | None) -> Reading:
        cpu_s, rss = self._usage(service)
        latency = errors = None
        before = self.last.get(service)
        if stats is not None:
            done = stats["requests"] - before["requests"] if before else 0
            if done > 0:
                latency = (stats["latency_ms"] - before["latency_ms"]) / done
                errors = (stats["errors"] - before["errors"]) / done
            self.last[service] = stats
        return {"latency_ms": latency, "error_rate": errors, "memory_mb": rss,
                "cpu_pct": None if seconds is None else 100 * cpu_s / seconds}

    def sample(self) -> dict[str, Reading]:
        """One reading per service since the last call: mean latency and error rate of the requests that
        finished (from /_stats), CPU % of one core and memory (from the OS)."""
        stats = dict(zip(SERVICES, self.pool.map(lambda s: self._http(s, "GET", "/_stats"), SERVICES)))
        now = time.monotonic()
        seconds, self.at = (None if self.at is None else now - self.at), now
        return {s: self._reading(s, stats[s], seconds) for s in SERVICES}

    def logs(self) -> list[tuple[float, str, str, str]]:
        lines = []
        for s in SERVICES:
            path = self.dir / f"{s}.log"
            for raw in (path.read_text(errors="replace").splitlines() if path.exists() else []):
                when, _, rest = raw.partition(" ")
                level, _, text = rest.partition(" ")
                try:
                    lines.append((float(when), s, level, text))
                except ValueError:  # a traceback's continuation line
                    continue
        return lines


def collect(bed: Bed, clock: Clock, ticks: int, actions: dict[int, list] | None = None) -> list[dict]:
    """`ticks` readings, running each action at the start of its tick."""
    out = []
    for k in range(ticks):
        for act in (actions or {}).get(k, []):
            act()
        clock.wait()
        out.append(bed.sample())
    return out
