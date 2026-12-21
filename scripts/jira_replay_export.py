"""Recorded investigations as replay fixtures for an engine ported from this one (the Jira app's JavaScript port).

    python scripts/jira_replay_export.py APP_DIR [RE3_DOCS_DIR]

The simulator (always), from runs/bench*.jsonl:
  eval/fixtures/sim-docs-176.json.gz  every distinct outage the recorded runs used, as the exact sherlog-incident/1
                                      document (byo.export): the numbers this engine computed on, digit for digit
  eval/records/sim-outages.jsonl      what this engine gives for each: the alarm, the full z-score and call-graph
                                      rankings, and the blast radius of the true cause
  eval/records/sim-runs.jsonl.gz      each recorded run, slim: variant, outage, model, every tool call (id, arguments,
                                      the services it showed abnormal), the suspects as submitted and as judged, the
                                      answer or the hand-over, and the blast radius of the answer. No prose.
RE3 (with RE3_DOCS_DIR, convert.py's documents), the 81 held-out test cases of runs/real-benchmark/re3:
  eval/fixtures/re3-docs-81.json.gz   the documents, as they were investigated
  eval/records/re3-rankings.jsonl     the recorded alarm and full z-score and call-graph rankings
  eval/records/re3-sherlog.jsonl      the recorded auto runs, slim as above

A call's `shows` and a suspect's `verified` are those of the recording's day (bench.showed_then), when a
get_dependencies call vouched for every abnormal neighbour too (it now vouches only for the service asked about) and
a get_logs call counted lines written in the healthy minutes (it now counts those written after them: where the two
differ, the call also says what it shows `now`). A suite is written only if
today's engine reproduces every recording in it. The simulator: the telemetry each run saw, each tool call's text,
each verdict under the rule of its day, and the same answer or hand-over under today's. RE3 (its tool text was
never committed): the alarm and both rankings, what each call showed, and that those calls explain each verdict.
No API calls.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bench  # noqa: E402
import byo  # noqa: E402
import investigate  # noqa: E402
import sim  # noqa: E402

RE3 = ROOT / "runs" / "real-benchmark" / "re3"
SUBMITTED = ("service", "fault_type", "reason", "confidence", "evidence")  # a suspect as the model sent it
KEPT = ("service", "fault_type", "confidence", "evidence", "verified")     # and as a slim record keeps it: no prose
SHA_CHARS = 16


def _json(value):
    """A value as a run file stores it: tuples become lists, floats round-trip exactly."""
    return json.loads(json.dumps(value))


def _compact(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _write(path: Path, text: str) -> None:
    """Write the file, gzipped when its name says so, and say how large it is."""
    # no timestamp in the gzip header: the same input, the same bytes
    path.write_bytes(gzip.compress(text.encode(), 9, mtime=0) if path.suffix == ".gz" else text.encode())
    print(f"{path.stat().st_size / 1024:8.0f} KB  {path.name}")


def _jsonl(rows: list[dict]) -> str:
    return "".join(_compact(r) + "\n" for r in rows)


def _read(doc: dict) -> sim.Incident:
    """The document as an upload is read, which is how a port reads it."""
    return byo.to_incident(byo.IncidentDoc.model_validate(doc))


def _no_ai(inc: sim.Incident, cause: str) -> dict:
    return {"alarm": inc.alarm, "now": inc.now, "zscore": sim.zscore_ranking(inc),
            "graph": investigate.graph_ranking(inc), "blast": investigate.blast_radius(inc, cause)}


def _unfenced(text: str) -> str:
    """An upload's log lines are fenced as data; the simulator's own were recorded without the fence."""
    return text.replace(investigate.LOGS_FENCE[0] + "\n", "").replace("\n" + investigate.LOGS_FENCE[1], "")


def _sim_run(variant: str, record: dict, inc: sim.Incident, read: sim.Incident) -> dict:
    """One recorded run, slim, after checking that today's engine reproduces it."""
    events, where = record["events"], f"{variant} {record['id']}"
    assert _json(investigate.telemetry_event(inc)) == events[0], f"{where}: the telemetry differs from the recording"
    offered = {t["name"] for t in bench.VARIANTS[variant][0]}
    then, today, tools, texts = {}, {}, [], []
    for event in (e for e in events if e["type"] == "tool"):
        assert event["id"] == "c0" or event["name"] in offered, f"{where}: {event['id']} used a tool the variant lacks"
        call = investigate.run_tool(inc, event["name"], event["args"], event["id"])
        assert _json(investigate._tool_event(call)) == event, f"{where}: {event['id']} differs from the recording"
        as_read = investigate.run_tool(read, event["name"], event["args"], event["id"])
        assert (_unfenced(as_read.text), as_read.shows) == (call.text, call.shows), f"{where}: {event['id']} as a doc"
        showed = bench.showed_then(inc, call)  # tests/test_reproducibility.py reproduces the recordings under it too
        assert call.shows <= showed, f"{where}: {event['id']} shows more today than it did"
        today = {**today, call.id: call}
        then = {**then, call.id: investigate.Call(call.id, call.name, call.args, call.text, showed, call.error)}
        # a logs call that showed more then than now says both: a port cannot tell which lines were in the healthy minutes
        now = {"now": sorted(call.shows)} if call.name == "get_logs" and call.shows != showed else {}
        tools.append({"id": call.id, "name": call.name, "args": call.args, "shows": sorted(showed), **now})
        texts.append(as_read.text)
    verdict = next(e for e in events if e["type"] == "verdict")
    raw = {"causes": [{k: c[k] for k in SUBMITTED} for c in verdict["causes"]],
           "ticket_note": verdict["ticket_note"], "customer_update": verdict["customer_update"]}
    judged_then = investigate.build_verdict(raw, then)
    assert judged_then == {k: verdict[k] for k in judged_then}, f"{where}: the recorded verdict does not reproduce"
    judged = investigate.build_verdict(raw, today)
    assert (judged["answer"], judged["escalation"]) == (verdict["answer"], verdict["escalation"]), where
    answer = verdict["answer"]
    return {
        "variant": variant, "id": record["id"], "route": [record.get("model") or bench.VARIANTS[variant][1]],
        "alarm": inc.alarm, "answer": answer, "escalation": verdict["escalation"],
        "causes": [{k: c[k] for k in KEPT} for c in verdict["causes"]],
        "blast": investigate.blast_radius(inc, answer)["explained"] if answer else None,
        "tools": tools,
        # every tool result the model read, as this engine words it for the document
        "text_sha": hashlib.sha256("\n".join(texts).encode()).hexdigest()[:SHA_CHARS],
    }


def export_sim(app: Path) -> None:
    docs, outages, runs, read = {}, [], [], {}
    for variant in bench.VARIANTS:
        for record in bench.load(bench.runs_path(variant)):
            hard = record.get("hard", False)  # runs recorded before hard mode have no such key
            inc = sim.simulate(record["root"], record["fault"], record["seed"], hard)
            oid = record["id"]
            if oid not in docs:
                docs[oid] = byo.export(inc)
                read[oid] = _read(docs[oid])
                given = _no_ai(inc, inc.root)
                assert given == _no_ai(read[oid], inc.root), f"{oid}: the document reads differently from the outage"
                outages.append({"id": oid, "root": inc.root, "fault": inc.fault, "seed": inc.seed, "hard": hard,
                                "decoy": inc.decoy, **given})
            runs.append(_sim_run(variant, record, inc, read[oid]))
    print(f"simulator: {len(docs)} outages, {len(runs)} runs, {sum(len(r['tools']) for r in runs)} tool calls")
    _write(app / "eval" / "fixtures" / f"sim-docs-{len(docs)}.json.gz", _compact(docs))
    _write(app / "eval" / "records" / "sim-outages.jsonl", _jsonl(outages))
    _write(app / "eval" / "records" / "sim-runs.jsonl.gz", _jsonl(runs))


def _re3_run(record: dict, inc: sim.Incident) -> dict:
    """One recorded auto run, slim, after checking that the engine shows what each call showed then, under the rules
    of the recording's day (bench.showed_then), and that those calls explain the verdict. A logs call that shows less
    under today's rule says what it shows `now`."""
    shows, tools, where = {}, [], record["case_id"]
    for t in record["tools"]:  # a hand-over holds two investigations; ids start again at c0, and the last one counts
        shows = {**({} if t["id"] == "c0" else shows), t["id"]: t["shows"]}
        call = investigate.run_tool(inc, t["name"], t["args"], t["id"])
        then = sorted(bench.showed_then(inc, call))
        assert then == t["shows"], f"{where}: {t['id']} showed {t['shows']} and the rule of its day gives {then}"
        assert call.shows <= set(then), f"{where}: {t['id']} shows more today than it did"
        now = {"now": sorted(call.shows)} if call.name == "get_logs" and sorted(call.shows) != then else {}
        tools.append({**{k: t[k] for k in ("id", "name", "args", "shows")}, **now})
    for c in record["causes"]:
        assert c["verified"] == any(c["service"] in shows.get(e, ()) for e in c["evidence"]), f"{where}: {c['service']}"
    return {
        "case_id": record["case_id"], "alarm": record["alarm"], "answer": record["answer"],
        "escalation": record["escalation"], "route": record["route"],
        "causes": [{k: c[k] for k in KEPT} for c in record["causes"]],
        "blast": record["blast"] and record["blast"]["explained"],
        "tools": tools,
    }


def export_re3(app: Path, docs_dir: Path) -> None:
    cases = json.loads((RE3 / "split.json").read_text())["test"]

    def recorded(method: str) -> dict[str, dict]:
        rows = map(json.loads, (RE3 / "test" / f"{method}.jsonl").read_text().splitlines())
        return {r["case_id"]: r for r in rows}

    zscore, graph, auto = recorded("zscore"), recorded("graph"), recorded("auto")
    docs, rankings, runs = {}, [], []
    for case in cases:
        docs[case] = json.loads((docs_dir / f"{case}.json").read_text())
        inc = _read(docs[case])
        row = {"case_id": case, "alarm": zscore[case]["alarm"], "now": zscore[case]["now"],
               "zscore": zscore[case]["ranks"], "graph": graph[case]["ranks"]}
        today = {"case_id": case, "alarm": inc.alarm, "now": inc.now, "zscore": sim.zscore_ranking(inc),
                 "graph": investigate.graph_ranking(inc)}
        assert row == today, f"{case}: today's engine does not give the recorded alarm and rankings for this document"
        assert graph[case]["alarm"] == auto[case]["alarm"] == row["alarm"], f"{case}: the records disagree on the alarm"
        rankings.append(row)
        runs.append(_re3_run(auto[case], inc))
    print(f"RE3: {len(docs)} cases, {sum(len(r['tools']) for r in runs)} tool calls")
    _write(app / "eval" / "fixtures" / f"re3-docs-{len(docs)}.json.gz", _compact(docs))
    _write(app / "eval" / "records" / "re3-rankings.jsonl", _jsonl(rankings))
    _write(app / "eval" / "records" / "re3-sherlog.jsonl", _jsonl(runs))


def main() -> None:
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    app = Path(sys.argv[1])
    for folder in ("fixtures", "records"):
        if not (app / "eval" / folder).is_dir():
            sys.exit(f"{app / 'eval' / folder} is not a directory: give the Jira app's repository")
    export_sim(app)
    if len(sys.argv) == 3:
        export_re3(app, Path(sys.argv[2]))


if __name__ == "__main__":
    main()
