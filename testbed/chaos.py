"""One outage on the real system, then rollbacks on request: what runs inside a Vercel Sandbox for the live chaos
lab (chaoslab.py drives it). Stdlib, testbed.bed and testbed.system only: no app code and no key in the sandbox.

    python3 -u -m testbed.chaos payments latency --tick-seconds 0.5

Prints one JSON object per line, flushed:
    {"type": "up"}                                       the eight services and the load generator answer
    {"type": "tick", "k": 0..ticks-1, "sample": {...}}   the recorded window; the fault starts at --onset
    {"type": "window", "start": ..., "logs": [...]}      the window is over: its wall-clock start and the logs
    {"type": "during", "sample": {...}}                  a reading while waiting for an instruction
    {"type": "after", "service": s, "k": k, "sample": {...}}  a reading after `s` was rolled back
    {"type": "after_done", "service": s}
    {"type": "stopped"}
With --events, every line is also appended to that file, so a server can read it in short polls. Instructions
arrive as a JSON file at --control, read and removed once a tick: {"rollback": "<service>"} or
{"stop": true}. With no instruction for --wait seconds the system is stopped.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

from testbed.bed import Bed, Clock
from testbed.system import SERVICES

REAL_TICK_SECONDS = 5.0  # sim.TICK_SECONDS: the sandbox gets no app code, so a test holds the two equal

FAULTS = ("latency", "errors", "cpu", "memory")  # sim.FAULTS; a test holds the two equal
DECOY_KINDS = ("cpu", "memory")


EVENTS: Path | None = None  # --events: every line also goes here, for a server that polls instead of streaming


def emit(event: dict) -> None:
    line = json.dumps(event, separators=(",", ":")) + "\n"
    sys.stdout.write(line)
    sys.stdout.flush()
    if EVENTS is not None:
        with EVENTS.open("a") as f:
            f.write(line)


def take_instruction(control: Path) -> dict | None:
    """The waiting instruction, removed so it runs once; None if there is none or it is not valid JSON yet."""
    try:
        text = control.read_text()
    except FileNotFoundError:
        return None
    try:
        instruction = json.loads(text)
    except ValueError:  # still being written: read it next tick
        return None
    control.unlink(missing_ok=True)
    return instruction if isinstance(instruction, dict) else None


def record(bed: Bed, clock: Clock, args: argparse.Namespace) -> None:
    for k in range(args.ticks):
        if k == args.onset:
            # the leak keeps pace with the sped-up clock (time runs TICK_SECONDS / tick_seconds times faster)
            bed.control(args.service, fault=args.fault, speed=REAL_TICK_SECONDS / args.tick_seconds)
        if args.decoy and k == args.decoy_onset:
            bed.control(args.decoy, decoy=args.decoy_kind, level=args.decoy_level)
        clock.wait()
        emit({"type": "tick", "k": k, "sample": bed.sample()})
    emit({"type": "window", "start": clock.wall, "tick_seconds": args.tick_seconds, "logs": bed.logs()})


def serve_instructions(bed: Bed, clock: Clock, args: argparse.Namespace) -> None:
    deadline = time.monotonic() + args.wait
    while time.monotonic() < deadline:
        instruction = take_instruction(args.control)
        if instruction and instruction.get("stop"):
            return
        service = (instruction or {}).get("rollback")
        if service is not None and service not in SERVICES:
            emit({"type": "refused", "service": str(service)[:40], "known": list(SERVICES)})
            continue
        if service in SERVICES:
            bed.control(service, rollback=True)
            for k in range(args.after_ticks):
                clock.wait()
                emit({"type": "after", "service": service, "k": k, "sample": bed.sample()})
            emit({"type": "after_done", "service": service})
            deadline = time.monotonic() + args.wait
            continue
        clock.wait()
        emit({"type": "during", "sample": bed.sample()})


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("service", choices=SERVICES)
    parser.add_argument("fault", choices=FAULTS)
    parser.add_argument("--ticks", type=int, default=120)
    parser.add_argument("--onset", type=int, default=90, help="the tick the fault starts at")
    parser.add_argument("--tick-seconds", type=float, default=0.5)
    parser.add_argument("--warmup", type=float, default=8.0, help="seconds of load before the window starts")
    parser.add_argument("--after-ticks", type=int, default=24, help="readings after a rollback")
    parser.add_argument("--wait", type=float, default=150.0, help="seconds to wait for an instruction")
    parser.add_argument("--control", type=Path, default=Path(tempfile.gettempdir()) / "sherlog-control.json")
    parser.add_argument("--events", type=Path, help="also append every line to this file")
    parser.add_argument("--decoy", choices=SERVICES)
    parser.add_argument("--decoy-kind", choices=DECOY_KINDS, default="cpu")
    parser.add_argument("--decoy-level", type=float, default=0.85)
    parser.add_argument("--decoy-onset", type=int)
    args = parser.parse_args(argv)
    if not 0 <= args.onset < args.ticks:
        parser.error("--onset must fall inside the window")
    if args.decoy == args.service:
        parser.error("the decoy must be another service")
    if args.decoy and args.decoy_onset is None:
        args.decoy_onset = args.onset
    return args


def main(argv: list[str] | None = None) -> None:
    global EVENTS
    args = parse(argv)
    args.control.unlink(missing_ok=True)
    EVENTS = args.events
    if EVENTS is not None:
        EVENTS.unlink(missing_ok=True)
    bed = Bed(0, Path(tempfile.mkdtemp(prefix="sherlog-chaos-")))
    try:
        bed.start()
        emit({"type": "up"})
        time.sleep(args.warmup)
        clock = Clock(args.tick_seconds)
        bed.sample()  # the counters the first tick is measured from
        record(bed, clock, args)
        serve_instructions(bed, clock, args)
    finally:
        bed.stop()
        emit({"type": "stopped"})


if __name__ == "__main__":
    main()
