"""Real chains of rollbacks on the running system, the next rollback chosen by the Jira app's own fix check.

    uv run --with-requirements requirements.txt --with psutil python -m testbed.chain --app ~/Desktop/sherlog-for-jira

The protocol, fixed before the first outage ran:

- New outages: the same plan as testbed.run (two normal, then one hard with a decoy) on another seed. A mode has
  only 32 pairs of service and fault, so some pairs of the first 30 come again; each is a new run of the system.
  Each starts the eight services and the load, warms up, and records 10 minutes with the planned fault injected at
  its onset.
- The first rollback is of a wrong service, by rule and not by a model: the service that looks worst after the
  culprit (the top of the window's z-score ranking with the culprit left out). It is rolled back for real.
- After every rollback, 2 minutes are recorded and the Jira app's fix check (plain code, no AI:
  eval/chain-step.mjs there) reads the 10 minutes ending then. If it says the outage is still going and names a
  service to look at next, that service is rolled back for real, and the check runs again.
- A chain ends when the check says the outage stopped or that its symptoms stopped, when it names nobody or a
  service already rolled back, or after MAX_ROLLBACKS rollbacks (the app's own limit for one incident).
- Rollbacks stay: a rolled-back decoy is not put back, as no team would restart a batch job it had just stopped.

Each chain's record is appended to runs/real-chain/outages.jsonl the moment it ends; a re-run skips finished ones.
No model is called and nothing is spent.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
import signal
import subprocess
import tempfile
import threading
import time
import traceback
from dataclasses import replace
from pathlib import Path

import bench
import byo
import sim
from testbed import outage as plan_
from testbed.bed import WARMUP_S, Bed, Clock, collect
from testbed.run import STAGGER_S, _record_window
from testbed.system import SERVICES

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "runs" / "real-chain"
CHAIN_SEED = 2027          # testbed.run's 30 outages are seed 2026
MAX_ROLLBACKS = 3          # the Jira app files at most three rollback requests for one incident
STEP = "eval/chain-step.mjs"
STEP_TIMEOUT_S = 60
_write = threading.Lock()


def chain_plan(normal: int, hard: int) -> list[plan_.Outage]:
    return [replace(o, id=o.id.replace("real-", "chain-")) for o in plan_.plan(normal, hard, CHAIN_SEED)]


def first_wrong(triage: dict, culprit: str) -> str:
    """The service that looks worst after the culprit: what a wrong first answer would most plausibly name."""
    return next(r["service"] for r in triage["zscore_ranking"] if r["service"] != culprit)


def next_rollback(found: dict, rolled: list[str]) -> str | None:
    """The service the chain rolls back next, or None when it ends: the check cleared or said the symptoms
    stopped, refused to judge, named nobody or a service already rolled back, or the limit is reached."""
    if found.get("cleared") is not False or found.get("partly") or len(rolled) >= MAX_ROLLBACKS:
        return None
    named = (found.get("next") or {}).get("next")
    return named if named and named not in rolled else None


def _self_check() -> None:
    """The chain's two rules on made-up answers: run at every start, so a broken rule stops the run before it."""
    still = {"cleared": False, "partly": False, "next": {"back": True, "next": "orders"}}
    assert next_rollback(still, ["gateway"]) == "orders"
    assert next_rollback(still, ["gateway", "orders"]) is None                      # never twice for one service
    assert next_rollback(still, ["a", "b", "c"]) is None                            # the limit
    assert next_rollback({"cleared": True}, ["gateway"]) is None
    assert next_rollback({"cleared": False, "partly": True, "next": None}, ["gateway"]) is None
    assert next_rollback({"cleared": False, "next": {"back": False, "next": None}}, ["gateway"]) is None
    assert next_rollback({"cleared": None, "refused": "no baseline"}, ["gateway"]) is None
    ranking = [{"service": "orders", "z": 9.0}, {"service": "gateway", "z": 4.0}, {"service": "auth", "z": 0.1}]
    assert first_wrong({"zscore_ranking": ranking}, "orders") == "gateway"
    assert first_wrong({"zscore_ranking": ranking}, "auth") == "orders"
    ids = [o.id for o in chain_plan(4, 2)]
    assert ids == ["chain-n00", "chain-n01", "chain-h00", "chain-n02", "chain-n03", "chain-h01"], ids


def app_check(node: str, app_dir: Path, calls: dict, series: dict, end: int, service: str) -> dict:
    """The Jira app's fix check on the recording so far, `service` rolled back (its eval/chain-step.mjs)."""
    step = subprocess.run([node, "--disable-warning=MODULE_TYPELESS_PACKAGE_JSON", STEP], cwd=app_dir, text=True, check=False,
                          input=json.dumps({"calls": calls, "series": series, "end": end, "service": service}),
                          capture_output=True, timeout=STEP_TIMEOUT_S)
    if step.returncode:
        raise RuntimeError(f"the app's fix check failed: {step.stderr[-400:]}")
    return json.loads(step.stdout)


def run_chain(bed: Bed, o: plan_.Outage, tick_seconds: float, out: Path, node: str, app_dir: Path) -> dict:
    started = time.time()
    bed.start()
    try:
        time.sleep(WARMUP_S)
        clock = Clock(tick_seconds)
        bed.sample()  # the counters the first tick is measured from
        window = _record_window(bed, o, clock)
        doc, filled = plan_.to_document(window, bed.logs(), clock.wall, tick_seconds)
        inc = plan_.incident(doc)
        text = json.dumps(doc)
        (out / "docs").mkdir(parents=True, exist_ok=True)
        (out / "docs" / f"{o.id}.json").write_text(text)
        triage = byo.triage(inc)
        series = {s: {m: list(v) for m, v in ms.items()} for s, ms in doc["series"].items()}
        steps, rolled, service = [], [], first_wrong(triage, o.service)
        while service:
            bed.control(service, rollback=True)
            after, missing = plan_.series_of(collect(bed, clock, plan_.ROLLBACK_TICKS))
            for s, ms in after.items():
                for m, v in ms.items():
                    series[s][m] += v
            end = len(series[SERVICES[0]][sim.METRICS[0]]) - 1
            found = app_check(node, app_dir, doc["calls"], series, end, service)
            rolled.append(service)
            steps.append({"service": service, "end": end, "filled_readings": missing, "after": after,
                          "lab": plan_.rollback_decision(doc, after), "check": found})
            service = next_rollback(found, rolled)
    finally:
        bed.stop()
    return {
        "id": o.id, "hard": o.hard, "bed": bed.index, "truth": o.truth(), "tick_seconds": tick_seconds,
        "doc": f"docs/{o.id}.json", "doc_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "window_start": clock.wall, "alarm": inc.alarm, "now": inc.now, "filled_readings": filled,
        "zscore_ranking": triage["zscore_ranking"], "steps": steps,
        "started_at": started, "finished_at": time.time(),
    }


def said(check: dict) -> str:
    return "stopped" if check.get("cleared") else "symptoms stopped" if check.get("partly") else "not stopped"


def _line(r: dict) -> str:
    t = r["truth"]
    chain = " -> ".join(f"{s['service']}{'*' if s['service'] == t['service'] else ''} ({said(s['check'])})"
                        for s in r["steps"])
    return f"{r['id']} bed{r['bed']} {t['service']}/{t['fault']}@{t['onset']} decoy={t['decoy']} | {chain}"


def bed_loop(bed: Bed, todo: queue.Queue, args) -> None:
    time.sleep(bed.index * args.stagger)
    while True:
        try:
            o = todo.get_nowait()
        except queue.Empty:
            return
        try:
            record = run_chain(bed, o, args.tick_seconds, args.out, args.node, args.app)
        except Exception:  # left out of the records, so the next run retries it
            print(f"{o.id} bed{bed.index} FAILED\n{traceback.format_exc()}", flush=True)
            continue
        with _write, (args.out / "outages.jsonl").open("a") as f:
            f.write(json.dumps(record) + "\n")
        print(_line(record), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--normal", type=int, default=20, help="normal outages")
    parser.add_argument("--hard", type=int, default=10, help="hard outages: with a decoy")
    parser.add_argument("--beds", type=int, default=2, help="copies of the system running at once (ports apart)")
    parser.add_argument("--app", type=Path, required=True, help="the Jira app's checkout, for its fix check")
    parser.add_argument("--node", default="node", help="the Node.js that runs the app's fix check")
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--work", type=Path, help="where the services keep logs and data (default: a temp dir)")
    parser.add_argument("--stagger", type=float, default=STAGGER_S, help="seconds between the beds' starts")
    parser.add_argument("--tick-seconds", type=float, default=sim.TICK_SECONDS, help=argparse.SUPPRESS)  # dev only
    args = parser.parse_args()
    _self_check()
    if args.tick_seconds != sim.TICK_SECONDS and args.out.resolve() == OUT.resolve():
        parser.error(f"a tick other than {sim.TICK_SECONDS} s is for trying the testbed out: give another --out")
    args.app = args.app.expanduser().resolve()
    if not (args.app / STEP).is_file():
        parser.error(f"{args.app / STEP} is missing: --app must be the Jira app's checkout")
    args.out.mkdir(parents=True, exist_ok=True)
    work = args.work or Path(tempfile.mkdtemp(prefix="sherlog-chain-"))
    done = {r["id"] for r in bench.load(args.out / "outages.jsonl")}
    todo: queue.Queue = queue.Queue()
    for o in chain_plan(args.normal, args.hard):
        if o.id not in done:
            todo.put(o)
    print(f"{todo.qsize()} chains to run on {args.beds} beds, {len(done)} done; work dir {work}", flush=True)
    beds = [Bed(i, work) for i in range(args.beds)]

    def shut_down(*_) -> None:
        for bed in beds:
            bed.stop()
        os._exit(1)

    signal.signal(signal.SIGTERM, shut_down)
    signal.signal(signal.SIGINT, shut_down)
    threads = [threading.Thread(target=bed_loop, args=(bed, todo, args), daemon=True) for bed in beds]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for bed in beds:
        bed.stop()
    print("finished", flush=True)


if __name__ == "__main__":
    main()
