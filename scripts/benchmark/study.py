"""Score every recorded method of a suite, ablations and new suites included, from the run records alone: AC@k,
Avg@5, a Wilson interval, cost, what the agent let through without a human, and exact McNemar tests against the
auto route, paired case by case. No API calls, standard library only.

    python scripts/benchmark/study.py re2|re3|ops|fse [--set test] [--reference auto-la12sf]

RCAEval suites score one root-cause service per case, folded as the benchmark's evaluator folds names (report.py).
The OTel suites (OPS-Lite, the RCABench FSE'26 benchmark) can name several root-cause services: a hit on any of them
counts, as their own evaluators count it. Writes <runs>/study-<set>.json and prints a table.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import report  # noqa: E402  (it puts the repository on sys.path)
from bench import mcnemar_p, wilson  # noqa: E402

RUNS = {"re2": report.RUNS, "re3": report.RUNS / "re3", "ops": report.ROOT / "runs" / "ops-lite",
        "fse": report.ROOT / "runs" / "rcabench-fse"}
REFERENCE = "auto"


def truths(runs: Path) -> dict[str, set[str]]:
    rows = report.load(runs / "answers.jsonl")
    return {r["case_id"]: set(r["services"]) if "services" in r else {r["service"]} for r in rows}


def ranked(record: dict, folded: bool) -> list[str]:
    return report.service_ranks(record["ranks"]) if folded else list(dict.fromkeys(s.lower() for s in record["ranks"]))


def method_files(runs: Path, subset: str) -> dict[str, Path]:
    files = {p.stem: p for p in sorted((runs / subset).glob("*.jsonl"))}
    files.update({p.stem: p for p in sorted((runs / "baselines").glob("*.jsonl")) if p.stem not in files})
    return files


def hits(recs: dict[str, dict], truth: dict[str, set[str]], folded: bool) -> dict[str, list[bool]]:
    return {c: [bool(set(ranked(r, folded)[:k]) & truth[c]) for k in range(1, 6)] for c, r in recs.items()}


def summary(recs: dict[str, dict], truth: dict[str, set[str]], folded: bool) -> dict:
    h = hits(recs, truth, folded)
    n = len(h)
    if not n:
        return {"n": 0}
    ac = [sum(v[k] for v in h.values()) / n for k in range(5)]
    costs = sorted(r["cost_usd"] for r in recs.values() if "cost_usd" in r)
    out = {"n": n, "AC@1": round(ac[0], 4), "AC@3": round(ac[2], 4), "AC@5": round(ac[4], 4),
           "Avg@5": round(sum(ac) / 5, 4), "AC@1_ci95": wilson(sum(v[0] for v in h.values()), n)}
    if costs:
        out |= {"cost_usd_total": round(sum(costs), 4), "cost_usd_median": costs[len(costs) // 2]}
    answered = [r for r in recs.values() if r.get("causes") is not None and r.get("answer")]
    if answered:
        right = sum(bool({report.to_service(r["answer"]) if folded else r["answer"].lower()} & truth[r["case_id"]])
                    for r in answered)
        first = [r for r in recs.values() if r.get("submitted")]
        shipped = sum(not ({report.to_service(r["submitted"][0]) if folded else r["submitted"][0].lower()}
                           & truth[r["case_id"]]) for r in first)
        out |= {"answered": len(answered), "wrong_when_answered": len(answered) - right,
                "right_when_answered": round(right / len(answered), 4),
                "wrong_if_first_suspect_always_shipped": shipped}
    return out


def paired(a: dict, b: dict, truth: dict, folded: bool) -> dict:
    both = sorted(set(a) & set(b))
    ha, hb = hits({c: a[c] for c in both}, truth, folded), hits({c: b[c] for c in both}, truth, folded)
    first, second = [ha[c][0] for c in both], [hb[c][0] for c in both]
    return {"n": len(both), "only_first_right": sum(x and not y for x, y in zip(first, second)),
            "only_second_right": sum(y and not x for x, y in zip(first, second)),
            "mcnemar_p": mcnemar_p(first, second)}


def build(suite: str, subset: str, reference: str = REFERENCE) -> dict:
    runs = RUNS[suite]
    split = json.loads((runs / "split.json").read_text())
    cases = set(split[subset])
    truth = truths(runs)
    folded = suite in ("re2", "re3")
    recs = {m: {r["case_id"]: r for r in report.load(p) if r["case_id"] in cases}
            for m, p in method_files(runs, subset).items()}
    if "auto" in recs:
        recs["auto-submitted"] = {c: {**r, "ranks": r["submitted"]} for c, r in recs["auto"].items()}
    out = {"suite": suite, "set": subset, "cases": len(cases),
           "methods": {m: summary(r, truth, folded) for m, r in recs.items()}}
    if reference in recs:
        out["reference"] = reference
        out["paired_vs_auto"] = {m: paired(recs[reference], r, truth, folded)
                                 for m, r in recs.items() if m != reference}
    return out


def main() -> None:
    suite = sys.argv[1]
    subset = sys.argv[sys.argv.index("--set") + 1] if "--set" in sys.argv else "test"
    reference = sys.argv[sys.argv.index("--reference") + 1] if "--reference" in sys.argv else REFERENCE
    out = build(suite, subset, reference)
    tail = "" if reference == REFERENCE else f"-vs-{reference}"
    (RUNS[suite] / f"study-{subset}{tail}.json").write_text(json.dumps(out, indent=1) + "\n")
    print(f"{suite} {subset}: {out['cases']} cases")
    print(f"{'method':32} {'n':>4} {'AC@1':>6} {'CI':>13} {'AC@3':>6} {'Avg@5':>6} {'$total':>8} {'vs ' + reference:>16}")
    for m, s in sorted(out["methods"].items(), key=lambda kv: -kv[1].get("AC@1", 0)):
        if not s["n"]:
            continue
        p = out.get("paired_vs_auto", {}).get(m)
        vs = f"{p['only_first_right']}/{p['only_second_right']} p={p['mcnemar_p']:.2g}" if p else ""
        ci = s["AC@1_ci95"]
        print(f"{m:32} {s['n']:>4} {s['AC@1']:>6.1%} {ci[0]:>6.1%}-{ci[1]:<6.1%} {s['AC@3']:>6.1%} "
              f"{s['Avg@5']:>6.3f} {s.get('cost_usd_total', 0):>8.2f} {vs:>16}")


if __name__ == "__main__":
    main()
