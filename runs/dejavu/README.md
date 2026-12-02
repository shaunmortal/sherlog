# DejaVu runs: Sherlog on two real companies' production telemetry

One record per injected fault: the true cause, the auto route's verified ranking (top 3), its answer or hand-over,
its cost, and the two no-AI rankings (top 3) on the same document. `results.json` is recomputed from these files by
`python -I scripts/dejavu/score.py summary runs/dejavu`; `tests/test_dejavu_score.py` checks it.

Data: DejaVu, Li et al., "Actionable and Interpretable Fault Localization for Recurring Failures in Online Service
Systems" (ESEC/FSE 2022), <https://zenodo.org/records/6955909>, CC BY 4.0. System A1 is an ISP's production system,
system B a bank's; the faults were injected by their engineers. The documents the agent read were made from it by
`scripts/dejavu/convert.py` (not committed: 24 MB, rebuilt from the download).
