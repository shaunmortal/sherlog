"""Sherlog on the OpenTelemetry Demo, through the product's own path for a team's monitoring (connect.py).

    OTEL_DEMO_DIR=~/opentelemetry-demo python otel_run.py fault paymentFailure 50% --out docs   # baseline, break, read, mend
    python otel_run.py recapture --out docs --dest docs-onset --onset-at-baseline              # read again, fault at 5 min
    python otel_run.py rank docs-onset/*-*.json                                                # the no-AI rankings, free
    python otel_run.py live docs-onset/*-*.json --budget-usd 2                                 # the agent, metered

The demo's flagd flags inject the faults; its collector turns traces into per-service rates, latencies and a call
graph (span metrics, service graph) and Docker stats give CPU and memory, all in Prometheus.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts" / "benchmark"))
import byo  # noqa: E402
import connect  # noqa: E402
import investigate  # noqa: E402
import sim  # noqa: E402

PROM = "http://localhost:9090"
FLAGS = Path(os.environ.get("OTEL_DEMO_DIR", "opentelemetry-demo")) / "src" / "flagd" / "demo.flagd.json"
RESOLVE = "http://localhost:8080/flagservice/flagd.evaluation.v1.Service/ResolveAll"
# the shop's application services: each serves requests and runs in a container of its own name
SERVICES = ("ad", "cart", "checkout", "currency", "email", "frontend", "frontend-proxy", "image-provider", "payment",
            "product-catalog", "quote", "recommendation", "shipping")
# the service each flag breaks (the demo's own source decides: src/<service> reads the flag)
TRUTH = {"adFailure": "ad", "adHighCpu": "ad", "adManualGc": "ad", "cartFailure": "cart",
         "emailMemoryLeak": "email", "paymentFailure": "payment", "productCatalogFailure": "product-catalog",
         "recommendationCacheFailure": "recommendation", "intlShippingSlowdown": "shipping"}
LEAKS = {"emailMemoryLeak", "recommendationCacheFailure"}  # memory stays high after the flag: restart to mend
ONLY = "|".join(SERVICES)
SERVER = f'span_kind="SPAN_KIND_SERVER",service_name=~"{ONLY}"'
RATE = "2m"  # email and payment serve a call every 20 s or so: over 1 minute their rates have holes
CALLS = f"sum by (service_name) (rate(traces_span_metrics_calls_total{{{SERVER}}}[{RATE}]))"
ERRORS = f'sum by (service_name) (rate(traces_span_metrics_calls_total{{{SERVER},status_code="STATUS_CODE_ERROR"}}[{RATE}]))'
CONTAINER = 'sum by (service_name) (label_replace({}{{container_name=~"%s"}}, "service_name", "$1", "container_name", "(.*)"))' % ONLY
LATENCY = (f"sum by (service_name) (rate(traces_span_metrics_duration_milliseconds_sum{{{SERVER}}}[{RATE}])) / "
           f"sum by (service_name) (rate(traces_span_metrics_duration_milliseconds_count{{{SERVER}}}[{RATE}]))")
HOLD = "last_over_time((({}) >= 0)[5m:5s])"  # no calls: 0/0 is NaN, dropped; the last real value is held 5 min
QUERIES = {
    "latency_ms": HOLD.format(LATENCY),
    "error_rate": HOLD.format(f"({ERRORS} or 0 * {CALLS}) / {CALLS}"),
    "cpu_pct": "100 * " + CONTAINER.format("container_cpu_utilization_ratio"),
    "memory_mb": CONTAINER.format("container_memory_usage_total_bytes") + " / 1048576",
}
BASELINE_S, AFTER_S = 420, 180
AFTER_ONSET_S = (sim.WINDOW_TICKS - sim.BASELINE_TICKS) * sim.TICK_SECONDS  # the fault begins where the baseline ends


def prom(query: str, at: float) -> list[dict]:
    url = f"{PROM}/api/v1/query?" + urllib.parse.urlencode({"query": query, "time": at})
    with urllib.request.urlopen(url, timeout=15) as r:
        return json.load(r)["data"]["result"]


def call_graph(at: float) -> dict[str, list[str]]:
    """Who calls whom among the services, as the traces of the 30 minutes up to `at` show it."""
    edges = prom("sum by (client, server) (increase(traces_service_graph_request_total[30m])) > 0", at)
    pairs = {(e["metric"]["client"], e["metric"]["server"]) for e in edges}
    return {s: sorted(t for c, t in pairs if c == s and t in SERVICES and t != s) for s in SERVICES}


def set_flag(name: str, variant: str) -> None:
    """Written from inside flagd-ui's container, so flagd's file watch sees it (a write from the Mac does not
    reach the Linux VM's watch), then checked by asking flagd itself."""
    flags = json.loads(FLAGS.read_text())
    assert variant in flags["flags"][name]["variants"], f"{name} has no variant {variant}"
    flags["flags"][name]["defaultVariant"] = variant
    subprocess.run(["docker", "exec", "-i", "flagd-ui", "bash", "-c", "cat > /app/data/demo.flagd.json"],
                   input=json.dumps(flags, indent=2).encode(), check=True)
    for _ in range(30):
        time.sleep(1)
        req = urllib.request.Request(RESOLVE, data=b'{"context":{}}', headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            resolved = {k: f.get("variant") for k, f in json.load(r)["flags"].items()}
        if resolved.get(name) == variant:
            return
    raise RuntimeError(f"flagd did not take {name}={variant}")


def capture(end: float) -> dict:
    source = connect.Source(url=PROM, queries=QUERIES, service_label="service_name", calls=call_graph(end))
    return connect.fetch_document(source, end)


def fault(args) -> None:
    truth = TRUTH[args.flag]
    print(f"{time.strftime('%H:%M:%S')} baseline {args.baseline}s, then {args.flag}={args.variant} for {args.after}s",
          flush=True)
    time.sleep(args.baseline)
    set_flag(args.flag, args.variant)
    start = time.time()
    time.sleep(args.after)
    end = time.time()
    set_flag(args.flag, "off")
    if args.flag in LEAKS:
        subprocess.run(["docker", "restart", truth], check=True, capture_output=True)
    case = f"{args.flag}-{time.strftime('%H%M', time.localtime(start))}"
    meta = {"case_id": case, "flag": args.flag, "variant": args.variant, "truth": truth,
            "fault_start": round(start, 1), "end": round(end, 1), "fault_ticks": round((end - start) / 5)}
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "cases.jsonl").open("a") as f:  # first: Prometheus keeps the data, so a case can be read again
        f.write(json.dumps(meta) + "\n")
    time.sleep(30)  # the newest samples reach Prometheus (5 s flushes) before reading up to `end`
    write_doc(args.out, meta)


def write_doc(out: Path, meta: dict) -> None:
    try:
        doc = capture(meta["end"])
    except ValueError as e:  # refused as an upload would be: said, and the case kept out
        print(f"{time.strftime('%H:%M:%S')} {meta['case_id']}: NOT READ: {e}", flush=True)
        return
    (out / f"{meta['case_id']}.json").write_text(json.dumps(doc))
    print(f"{time.strftime('%H:%M:%S')} {meta['case_id']}: {len(doc['series'])} services", flush=True)


def recapture(args) -> None:
    """Every case read again from Prometheus, so all the documents come from the same queries. With --onset-at-baseline
    each is read as the ten minutes from five minutes before its flag went on: the five healthy minutes an upload's
    alarm takes as normal, then the fault (otherwise noise before the fault can set the alarm off)."""
    dest = args.dest or args.out
    dest.mkdir(parents=True, exist_ok=True)
    lines = [line for line in (args.out / "cases.jsonl").read_text().split("\n") if line]
    if dest != args.out:
        (dest / "cases.jsonl").write_text("\n".join(lines) + "\n")
    for line in lines:
        meta = json.loads(line)
        if args.onset_at_baseline:
            meta = {**meta, "end": meta["fault_start"] + AFTER_ONSET_S}
        write_doc(dest, meta)


def load(path: Path) -> sim.Incident:
    return byo.to_incident(byo.IncidentDoc.model_validate_json(path.read_text()))


def truths(paths: list[Path]) -> dict[str, str]:
    rows = [json.loads(line) for p in {p.parent for p in paths} for line in (p / "cases.jsonl").read_text().split("\n")
            if line]
    return {r["case_id"]: r["truth"] for r in rows}


def rank(args) -> None:
    truth = truths(args.docs)
    first = {"zscore": 0, "robust": 0, "graph": 0}
    for path in args.docs:
        inc = load(path)
        ranks = {m: list(f(inc))[:3] for m, f in (("zscore", sim.zscore_ranking), ("robust", sim.robust_ranking),
                                                  ("graph", investigate.graph_ranking))}
        first = {m: n + (ranks[m][0] == truth[path.stem]) for m, n in first.items()}
        print(path.stem, "truth", truth[path.stem], "alarm", inc.alarm, json.dumps(ranks))
    print("right first, of", len(args.docs), json.dumps(first))


def live(args) -> None:
    import anthropic
    import run as runner
    truth = truths(args.docs)
    client = runner.Metered(anthropic.Anthropic(timeout=runner.API_TIMEOUT_SECONDS, max_retries=runner.API_RETRIES))
    out = args.docs[0].parent / f"live-{args.method}.jsonl"
    done = {json.loads(line)["case_id"] for line in out.read_text().split("\n") if line} if out.exists() else set()
    for path in args.docs:
        if path.stem in done or client.usd + args.reserve_usd > args.budget_usd:
            continue
        inc = load(path)
        started = time.monotonic()
        events = [e for e in investigate.incident_events(inc, client=client, model=runner.LIVE[args.method])
                  if e["type"] not in ("telemetry", "truth")]
        record = {**runner.slim(path.stem, args.method, inc, events, time.monotonic() - started),
                  "truth": truth[path.stem]}
        with out.open("a") as f:
            f.write(json.dumps(record) + "\n")
        print(f"{path.stem} truth {record['truth']} answer {record['answer']} ranks {record['ranks'][:3]} "
              f"route {record['route']} ${record['cost_usd']:.4f} (total ${client.usd:.4f}) {record['errors'] or ''}",
              flush=True)
    print(f"metered ${client.usd:.4f}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fault")
    f.add_argument("flag", choices=tuple(TRUTH))
    f.add_argument("variant")
    f.add_argument("--out", type=Path, default=Path("docs"))
    f.add_argument("--baseline", type=int, default=BASELINE_S)
    f.add_argument("--after", type=int, default=AFTER_S)
    rc = sub.add_parser("recapture")
    rc.add_argument("--out", type=Path, default=Path("docs"))
    rc.add_argument("--dest", type=Path, help="where the documents go (default: --out)")
    rc.add_argument("--onset-at-baseline", action="store_true")
    r = sub.add_parser("rank")
    r.add_argument("docs", type=Path, nargs="+")
    lv = sub.add_parser("live")
    lv.add_argument("docs", type=Path, nargs="+")
    lv.add_argument("--method", choices=("auto", "haiku", "opus"), default="auto")
    lv.add_argument("--budget-usd", type=float, required=True)
    lv.add_argument("--reserve-usd", type=float, default=0.4)
    args = parser.parse_args()
    {"fault": fault, "recapture": recapture, "rank": rank, "live": live}[args.cmd](args)


if __name__ == "__main__":
    main()
