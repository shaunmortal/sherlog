# The harm rule: decoy outages before and after (3 December 2026)

Moriarty, the villain agent, fools Sherlog with a decoy: a harmless CPU or memory jump on another service, at the
same time as the real fault. In the real lab it won its first three duels, and two more against an earlier wording of the fix.
So the agent's prompt gained one rule (`HARM_NOT_SIZE` in `investigate.py`): weigh the harm, not the size of a
deviation, since a service whose CPU or memory jumped while its own latency and errors stayed normal slows nobody
down; and when nothing is slow but CPU or memory moved on more than one service, a reading that keeps climbing (a
leak) is more likely the cause than one that jumped and holds. The prompt every earlier recorded run used is kept,
byte for byte, as `RECORDED_SYSTEM`, and a test pins it.

## The 44 decoy outages of the controlled benchmark (Claude Haiku 5.5 alone, `bench.py --variant hard-haiku`)

| Run | First suspect right | Answered | Answered wrong | Decoy as first suspect |
|---|---|---|---|---|
| `0-recorded-rule.jsonl`: the prompt before the change, re-run the same day | 38 | 33 | **5** | 6 |
| `1-harm-rule.jsonl`: the harm rule alone | 44 | 39 | 0 | 0 |
| `2-leak-rule-with-logs.jsonl`: + a leak rule that also trusted a "routine reason" in logs | 43 | 39 | 1 | 1 |
| `3-leak-rule-narrowed.jsonl`: + the leak rule only when nothing is slow or failing | 43 | 41 | 0 | 1 |
| `4-final.jsonl`: + the leak rule only when comparing two CPU or memory readings (live) | 43 | 41 | 1 | 1 |

`python3 -I runs/decoy-rule/score.py runs/decoy-rule/*.jsonl` prints the table's numbers. The cases that stay
wrong (`frontend-latency-2000`, `checkout-latency-2008`) were wrong before the change too, and flip between runs.

**Read it as a fix, not a measurement.** The rule was written after looking at these cases' failures, and its
wording was changed twice on the same 44 cases (the second wording opened a loophole, run 2); so they are not a
held-out test. The real lab's evidence is small: with the final wording, Sherlog won both duels it fought
(Moriarty broke `gateway` with latency and hid a CPU decoy on `auth`, the plan that had beaten the narrowed wording
once; Sherlog answered `gateway` at 85% and the real rollback ended the outage). With the earlier wordings it won
one duel and lost three; with the recorded prompt it won none of three.

## Where the rule applies: only where every service measures its own harm

The rule was then run on the 252 real outages of the public benchmark (`runs/real-benchmark/test/auto-harm-rule.jsonl`,
same converted cases, the no-AI rankings reproduced 252 of 252): AC@1 fell from 92.5% to 89.7% (9 cases only the
recorded prompt got right, 2 only the rule did; McNemar p = 0.065), with the same 6 wrong answers. Seven of the nine
were CPU and disk faults: in real telemetry a busy service's own latency is often not measured, or stays normal, and
the slowness shows in its callers, so "its latency stayed normal, so it slows nobody" is not true there.

So the rule is given only to an incident whose services measure their own latency and errors: the shop's simulator
and Sherlog's real lab (`self_measured`, set by `chaoslab.recorded`). Uploads, the Jira app's files, the MCP
connector and every real benchmark keep the recorded rules, the prompt the published numbers were measured with.
