"""A general-purpose agent baseline: Claude with a code sandbox and the same telemetry Sherlog's agent sees, and none
of Sherlog's tools, prompt rules, citation check, confidence gate or routing.

    uv run --env-file .env --with-requirements requirements.txt python scripts/benchmark/general_agent.py DOCS_DIR \\
        --set test --model haiku --budget-usd 3 --workers 4 --full-dir FULL_DIR

Each case's document is cut to what Sherlog's agent may see (every tick up to 4 ticks after its alarm, and the log
lines up to then), uploaded as incident.json into Anthropic's code-execution sandbox, and the model is asked for a
ranking of up to 5 services. Its ranking is scored as given: nothing is verified. Records go to
runs/real-benchmark/<set>/general-<model>.jsonl (no model text: it can quote the telemetry; that goes to
--full-dir). Cases run in run.py's seeded order, so a run the budget stops leaves a random remainder.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run as runner  # noqa: E402  (run.py's loaders, seeded order and paths; it puts the repository on sys.path)
import bench  # noqa: E402
import investigate  # noqa: E402
import sim  # noqa: E402

TOOL = {"type": "code_execution_20260521", "name": "code_execution"}
MAX_TOKENS = 16000
MAX_RESUMES = 4  # each paused turn already ran up to 10 sandbox steps
MAX_RANKED = 5
RANKING = re.compile(r'\{\s*"ranking"\s*:\s*\[[^\]]*\]\s*\}')
PROMPT = """An alarm just fired in a system of {n} services. incident.json, in your working directory, holds what is \
known so far: per service, metric time series at {tick} s per tick ("series"; ticks 0 to {now}, where ticks 0 to \
{base_end} were the healthy baseline and the alarm fired at tick {alarm}), the warning and error log lines with the \
tick and the service each is about ("logs"), and the call graph ("calls": each service and the services it calls).

Find the service whose fault caused the alarm. Analyse the data with code as you see fit. End your reply with one line \
of JSON and nothing after it: {{"ranking": ["the most likely root-cause service", ...]}}, up to {k} services named \
exactly as in the file, most likely first."""


def visible(doc: dict, now: int) -> dict:
    """The document cut to the ticks Sherlog's agent sees."""
    series = {s: {m: v[:now + 1] for m, v in ms.items()} for s, ms in doc["series"].items()}
    return {**doc, "series": series, "logs": [line for line in doc.get("logs", []) if line["tick"] <= now]}


def parse_ranking(text: str, services: list[str]) -> list[str]:
    """The last {"ranking": [...]} in the reply, kept to known services (any case), first mention, at most 5."""
    found = RANKING.findall(text)
    if not found:
        return []
    try:
        named = json.loads(found[-1])["ranking"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return []
    canon = {s.lower(): s for s in services}
    out: list[str] = []
    for name in named:
        s = canon.get(str(name).strip().lower())
        if s and s not in out:
            out.append(s)
    return out[:MAX_RANKED]


def ask(meter, files, model: str, doc: dict, inc: sim.Incident) -> tuple[str, dict, int]:
    """One investigation: upload, ask, resume paused turns; returns the reply's text, token usage and sandbox calls."""
    prompt = PROMPT.format(n=len(inc.services), tick=sim.TICK_SECONDS, now=inc.now, alarm=inc.alarm,
                           base_end=sim.BASELINE_TICKS - 1, k=MAX_RANKED)
    upload = files.upload(file=("incident.json", json.dumps(visible(doc, inc.now)).encode(), "application/json"))
    usage = {"input_tokens": 0, "output_tokens": 0, "model_calls": 0}
    said: list = []
    try:
        user = {"role": "user", "content": [{"type": "text", "text": prompt},
                                            {"type": "container_upload", "file_id": upload.id}]}
        container = None
        for _ in range(MAX_RESUMES + 1):
            messages = [user, {"role": "assistant", "content": said}] if said else [user]
            response = meter.beta.messages.create(model=model, max_tokens=MAX_TOKENS, messages=messages,
                                                  tools=[TOOL], **({"container": container} if container else {}))
            usage = {"input_tokens": usage["input_tokens"] + response.usage.input_tokens,
                     "output_tokens": usage["output_tokens"] + response.usage.output_tokens,
                     "model_calls": usage["model_calls"] + 1}
            container = getattr(response.container, "id", None) or container
            said = [*said, *response.content]
            if response.stop_reason != "pause_turn":
                break
    finally:
        files.delete(upload.id)
    text = "".join(b.text for b in said if b.type == "text")
    return text, usage, sum(b.type == "server_tool_use" for b in said)


def run_case(meter, files, model: str, case_id: str, path: Path) -> tuple[dict, dict]:
    doc = json.loads(path.read_text())
    inc = runner.load_incident(path)
    started, errors, text, usage, steps = time.monotonic(), [], "", None, 0
    for attempt in range(runner.RETRIES + 1):
        try:
            text, usage, steps = ask(meter, files, model, doc, inc)
            break
        except Exception as e:  # noqa: BLE001  (an API failure is recorded and the case retried, never a crash)
            errors.append(f"{type(e).__name__}: {e}"[:300])
            time.sleep(20 * (attempt + 1))
    ranks = parse_ranking(text, list(inc.services))
    cost = round(bench.cost_usd(usage, model) or 0.0, 6)
    record = {"case_id": case_id, "method": f"general-{model}", "alarm": inc.alarm, "now": inc.now,
              "ranks": ranks, "answer": ranks[0] if ranks else None, "usage": {model: usage}, "cost_usd": cost,
              "sandbox_calls": steps, "wall_s": round(time.monotonic() - started, 1), "errors": errors}
    return record, {"case_id": case_id, "model": model, "text": text}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("docs", type=Path)
    parser.add_argument("--suite", choices=tuple(runner.SUITES), default="re2")
    parser.add_argument("--set", choices=("dev", "test"), required=True)
    parser.add_argument("--model", choices=tuple(investigate.MODELS), default="haiku")
    parser.add_argument("--seed", type=int, default=runner.SEED)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--budget-usd", type=float, required=True)
    parser.add_argument("--reserve-usd", type=float, default=0.25)
    parser.add_argument("--full-dir", type=Path, required=True)
    parser.add_argument("--cases", nargs="*", help="only these case ids (in this order)")
    parser.add_argument("--lookahead", type=int, help="ticks shown after the alarm (sim.LOOKAHEAD_TICKS, 4 as Sherlog)")
    parser.add_argument("--scale-floor", action="store_true", help="the alarm as Sherlog's sim.SCALE_FLOOR variant")
    parser.add_argument("--variant", default="", help="records go to general-<model>-<variant>.jsonl")
    args = parser.parse_args()
    sim.SCALE_FLOOR = args.scale_floor
    if args.lookahead is not None:
        sim.LOOKAHEAD_TICKS = args.lookahead
    name = f"general-{args.model}-{args.variant}" if args.variant else f"general-{args.model}"

    import anthropic
    model = investigate.MODELS[args.model]
    runs = runner.SUITES[args.suite]
    split = json.loads((runs / "split.json").read_text())
    out = runs / args.set / f"{name}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    args.full_dir.mkdir(parents=True, exist_ok=True)
    full = args.full_dir / f"{args.set}-{name}.jsonl"
    ids = args.cases or runner.seeded(split[args.set], args.seed)
    assert set(ids) <= set(split[args.set]), "a case outside the chosen set"
    todo = [c for c in ids if c not in runner.done_ids(out)][:args.limit]
    api = anthropic.Anthropic(timeout=runner.API_TIMEOUT_SECONDS, max_retries=runner.API_RETRIES)
    meter = runner.Metered(api)
    lock, in_flight, pending = threading.Lock(), [0], list(todo)

    def next_case() -> str | None:
        with lock:
            if not pending or meter.usd + (in_flight[0] + 1) * args.reserve_usd > args.budget_usd:
                return None
            in_flight[0] += 1
            return pending.pop(0)

    def worker() -> int:
        n = 0
        while (case_id := next_case()) is not None:
            record, text = run_case(meter, api.files, model, case_id, args.docs / f"{case_id}.json")
            with lock:
                in_flight[0] -= 1
                with out.open("a") as f:
                    f.write(json.dumps(record) + "\n")
                with full.open("a") as f:
                    f.write(json.dumps(text) + "\n")
                print(f"{case_id} {record['method']}: ranks {record['ranks'][:3]} ${record['cost_usd']:.4f} "
                      f"(metered ${meter.usd:.4f}) {record['errors'] or ''}", flush=True)
            n += 1
        return n

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        finished = sum(f.result() for f in as_completed([pool.submit(worker) for _ in range(args.workers)]))
    print(f"{finished} of {len(todo)} cases, metered ${meter.usd:.4f}; {len(pending)} not started (budget)")
    with (runs / "spend.jsonl").open("a") as f:
        f.write(json.dumps({"set": args.set, "method": name, "cases": finished,
                            "usd": round(meter.usd, 6), "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}) + "\n")


if __name__ == "__main__":
    main()
