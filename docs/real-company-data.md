# Real companies' production data

Data: DejaVu, Li et al., ESEC/FSE 2022, <https://zenodo.org/records/6955909>, CC BY 4.0

The public benchmark in [Real outages](real-benchmark.md) comes from microservice demo systems run in a lab. This
page asks a harder question: does Sherlog hold up on telemetry from systems real companies run? The DejaVu dataset
has exactly that: the production telemetry of **an ISP** (system A1: 17 components, 78 faults) and **a bank**
(system B: 29 components, 158 faults), with faults their engineers injected and labelled. Sherlog ran once on every
fault, with nothing tuned on these cases: the same prompt, tools, verifier and 80% rule as the live app, on the auto
route (Claude Haiku 5.5 first, Claude Opus 5.5 when needed).

## Results

| AC@1: the true cause ranked first | ISP · 78 faults | Bank · 158 faults |
|---|---:|---:|
| **Sherlog, auto route** | **70.5%** | **79.1%** |
| Sherlog's call-graph rule, no AI, the same documents | 57.7% | 65.8% |
| Sherlog's z-score ranking, no AI, the same documents | 48.7% | 57.0% |
| DejaVu, as its paper reports (trained on labelled past faults) | 77%¹ | 66% |
| Random forest, as the DejaVu paper reports (trained on labelled past faults) | 73%¹ | **84%** |

¹ The paper's system A is A1 and A2 together, so these two numbers are not directly comparable with A1 alone.

- **Ahead of the no-AI rule on the same data, case by case.** On the ISP, Sherlog was right where the call-graph rule
  was wrong in 12 faults and the reverse in 2 (exact McNemar test, p = 0.013); on the bank, 27 and 6 (p = 0.00032).
- **Methods trained on the company's own labelled faults can do better.** On the bank, the paper's random forest
  ranks the cause first in 84%, against Sherlog's 79.1%; on the ISP, the paper's DejaVu reports 77% on A1 and A2
  together. Sherlog was trained on none of these faults and needs no labelled history: it reads one window of
  telemetry and the call graph.
- **It hands over often here.** Sherlog answered on its own in 32 of 78 ISP faults (29 right) and 91 of 158 bank
  faults (83 right), and handed the rest to a person: 46 and 67 hand-overs, 45 and 64 of them because it was under
  80% sure (the others: a citation that failed the check, no suspect, or no alarm). Its first suspect counts in the AC@1 above in every case, the hand-overs included.
- **Cost:** $6.37 for the 78 ISP faults and $10.54 for the 158 bank faults.

## How the documents were made

[`scripts/dejavu/convert.py`](../scripts/dejavu/convert.py) turns each fault into a `sherlog-incident/1` document:

- **Window.** 120 one-minute samples, the fault at sample 60. Sherlog's clock labels are scaled (one sample per tick),
  so the alarm and the tools work unchanged.
- **Metrics.** Up to 10 per component, chosen without the labels: the metrics that moved most against the window's
  own baseline (largest absolute z-score).
- **Call graph.** The ISP's call and deployment edges (a container depends on its host); the bank's Dependency edges
  through Instantiate.
- **Truth.** The labelled root-cause component, kept in a separate `answers.jsonl` the agent never sees.

The documents themselves (24 MB) are not committed; `convert.py` rebuilds them from the download. The per-fault
records are: [`runs/dejavu/`](../runs/dejavu/) holds, for every fault, the true cause, the agent's ranking and answer,
its cost and both no-AI rankings, and `results.json` is recomputed from them with no key:

```bash
python -I scripts/dejavu/score.py summary runs/dejavu
```

## Limitations

- **One run per fault, one route.** Opus alone and Sonnet were not run here.
- **The paper's numbers are quoted, not re-run.** DejaVu and the random forest were not run by us on these exact
  documents, and the paper's system A is not the same as A1.
- **The metric choice is ours.** A different choice of up to 10 metrics per component could move every method's
  numbers, ours and the no-AI rules' alike.
- **Faults are injected,** as in every public dataset of this kind: real systems, real telemetry, but planned faults.
