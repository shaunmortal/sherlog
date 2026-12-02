# The controlled benchmark: decoy mode and the rollback replay

A simulated shop where every outage replays from its seed, which gives two things real data cannot: a decoy mode, and the rollback replay. **132 normal outages**, three for every service and fault type (seeds 1000–1131), and **44 hard-mode outages** with a decoy (seeds 2000–2043). None were looked at while the prompt and tools were built. "Cause first" means the true cause was ranked first *and* its citations were verified. Every figure in the tables is in [`runs/evidence.json`](../runs/evidence.json), computed from the recorded runs in [`runs/`](../runs).

Chart: [results.svg](../media/results.svg)

| Method | Cause first, normal · hard | Answered alone, normal · hard | Wrong answers, hard | Median cost |
|---|---:|---:|---:|---:|
| No AI: rank services by z-score | 83% · 66% | always | 15 | – |
| No AI: robust z-score (median and MAD) | 78% · 57% | always | 19 | – |
| No AI: call-graph rule | 99% · 91% | always | 4 | – |
| Claude Opus 5.5, one prompt, no tools | 100% · 80% | 107 · 4 | 0 | $0.020 |
| Sherlog agent on Claude Haiku 5.5 | 100% · 86% | 129 · 33 | 5 | $0.0015 |
| Sherlog agent on Claude Sonnet 5.5 | 100% · 86% | 130 · 24 | 2 | $0.014 |
| **Sherlog agent on Claude Opus 5.5** | **100% · 98%** | **132 · 29** | **0** | $0.047 |
| **Sherlog auto** (Haiku first, then Opus) | 100% · 91% | 132 · 34 | 4 | **$0.0015** |

No Claude method answered a normal outage wrong. The no-AI methods always name a service, so every miss is a wrong answer: on normal outages, 23 for the z-score ranking, 29 for the robust z-score and 1 for the call-graph rule. Median cost is per normal outage. Auto was not run on its own: its rows apply the live route's handoff rule to the recorded Haiku and Opus runs on the same outages, paying for both when Haiku hands over.

- **The agent beats the z-score ranking.** The Opus agent was right where the z-score ranking was wrong in 23 normal and 14 hard outages, never the reverse (exact McNemar test, p = 2.4e-7 and p = 0.0001).
- **The no-AI call-graph rule.** Among the services that stayed abnormal, it names the one that explains the most of the others through the call graph (each must be it or one of its callers), ties broken by z-score: the blast-radius check's reasoning, with no logs and no AI. It names the cause first in 131 of 132 normal and 40 of 44 hard outages. The Opus agent was right where the rule was wrong in 1 normal and 3 hard outages, and never the reverse.
- **What the AI adds over the rule.** The rule always answers, so in hard mode it was wrong in 4 of 44, each time naming the decoy. The Opus agent answered 29 on its own, all right, and handed the other 15 to a human, each with a ticket note. Every answer also comes with reasoning a person can read, citations code can check, and a customer update. The rollback replay is not AI and checks the rule's answers too: see the gate what-if below.
- **Investigation turns a guess into an answer.** One prompt with no tools was as accurate on normal outages, but sure enough to answer only 107 of 132, and 4 of 44 hard ones.
- **The blast-radius check catches the z-score ranking's mistake.** On normal outages it flags all 23 of the z-score ranking's wrong answers and only 1 of the Opus agent's 132 right ones. In hard mode it flags all 29 of the Opus agent's answers, because the decoy is never explained.

## The rollback replay, over the recorded answers

The rollback test was applied offline to every recorded answer: each outage was re-simulated from its seed with the answer rolled back. No API calls; `python bench.py --report` recomputes it. The numbers below show how the gate behaves in the simulator.

| Method | Normal: answers · proven | Hard: answers · proven | Hard: wrong answers · caught | Right answers rejected |
|---|---:|---:|---:|---:|
| Claude Opus 5.5, one prompt | 107 · 107 | 4 · 4 | 0 · 0 | 0 |
| Agent on Haiku 5.5 | 129 · 129 | 33 · 28 | 5 · 5 | 0 |
| Agent on Sonnet 5.5 | 130 · 130 | 24 · 22 | 2 · 2 | 0 |
| Agent on Opus 5.5 | 132 · 132 | 29 · 29 | 0 · 0 | 0 |
| Auto | 132 · 132 | 34 · 30 | 4 · 4 | 0 |

The 7 wrong answers it caught, 5 from Haiku and 2 from Sonnet, replay for free as C1–C7 in the console's Replay tab, listed by [`GET /api/replays`](https://sherlog-jade.vercel.app/api/replays) as `caught` (numbers 177 to 183). Each went out with its citations verified and 80% to 88% confidence, each named the decoy, and in each the rollback leaves the alarm on.

## What if the rollback were the answer gate? (offline what-if)

Today Sherlog answers when its top suspect's citations are verified and it is at least 80% confident. This **what-if over the recorded verdicts** asks what would happen if it answered whenever the rollback proves the top suspect, its citations verified, whatever its confidence. Hard mode, 44 outages, answered · right:

| Method | Today: 80% confidence gate | Rollback gate | Either gate |
|---|---:|---:|---:|
| Claude Opus 5.5, one prompt | 4 · 4 | 34 · 34 | 34 · 34 |
| Agent on Haiku 5.5 | 33 · 28 | 37 · 37 | 42 · 37 |
| Agent on Sonnet 5.5 | 24 · 22 | 37 · 37 | 39 · 37 |
| Agent on Opus 5.5 | 29 · 29 | 42 · 42 | 42 · 42 |

With the rollback as the gate, no method answers wrong in the simulator, and Opus answers 42 hard outages instead of 29. Adding it to today's gate does not remove a wrong answer, because those answers were confident. On normal outages the rollback gate answers all 132, all right, for every method here. Auto is left out: its handoff to Opus itself depends on the confidence gate. The rollback gate does not need the AI: applied to the no-AI call-graph rule's first pick on the same seeds, it would answer 131 of 132 normal and 39 of 44 hard outages, all right, against the Opus agent's 132 and 42 (computed with `investigate.graph_ranking` and `investigate.rollback_check`; not part of `bench.py --report`). **The live product still uses the confidence gate** and shows the rollback result as extra evidence.

## Normal benchmark, every method, with intervals · 132 outages

| Method | Cause first | In top 3 | Answered alone | Right when it answered | Median cost |
|---|---:|---:|---:|---:|---:|
| No AI: z-score ranking | 83% [75–88] | 100% | always | 83% | – |
| No AI: robust z-score (median and MAD) | 78% [70–84] | 100% | always | 78% | – |
| No AI: call-graph rule | 99% [96–100] | 100% | always | 99% | – |
| Claude Opus 5.5, one prompt, no tools | 100% [97–100] | 100% | 107 of 132 | 100% | $0.020 |
| Sherlog agent on Claude Haiku 5.5 | 100% [97–100] | 100% | 129 of 132 | 100% | $0.0015 |
| Sherlog agent on Claude Sonnet 5.5 | 100% [97–100] | 100% | 130 of 132 | 100% | $0.014 |
| Sherlog agent on Claude Opus 5.5 | 100% [97–100] | 100% | 132 of 132 | 100% | $0.047 |
| Sherlog auto (Opus needed in 4) | 100% [97–100] | 100% | 132 of 132 | 100% | $0.0015 |

Brackets are 95% Wilson intervals. By fault type, the z-score ranking names the cause first in 76% of latency faults, 76% of error faults, 79% of CPU faults and 100% of memory leaks; the Opus agent in 100% of each. An agent without `get_logs` scored 100% [92–100] on 44 normal outages, where the call-graph rule scored 98%. Every Claude method was right in the call-graph rule's one normal miss and never the reverse (exact McNemar p = 1.0).

## Hard mode, every method, with intervals · 44 outages with a decoy

| Method | Cause first | Answered alone | Right when it answered | Median cost |
|---|---:|---:|---:|---:|
| No AI: z-score ranking | 66% [51–78] | always | 66% | – |
| No AI: robust z-score (median and MAD) | 57% [42–70] | always | 57% | – |
| No AI: call-graph rule | 91% [79–96] | always | 91% | – |
| Claude Opus 5.5, one prompt, no tools | 80% [66–89] | 4 of 44 | 100% | $0.023 |
| Sherlog agent on Claude Haiku 5.5 | 86% [73–94] | 33 of 44 | 85% | $0.0023 |
| Sherlog agent on Claude Sonnet 5.5 | 86% [73–94] | 24 of 44 | 92% | $0.016 |
| Sherlog agent on Claude Opus 5.5 | 98% [88–100] | 29 of 44 | 100% | $0.056 |
| Sherlog auto (Opus needed in 12) | 91% [79–96] | 34 of 44 | 88% | $0.0024 |

The z-score ranking's 15 misses name the decoy 7 times; the call-graph rule's 4 misses all name it. Against the call-graph rule, paired outage by outage (only the method right · only the rule right, exact McNemar p): one-prompt Opus 0 · 5, p = 0.06; Haiku agent 2 · 4, p = 0.69; Sonnet agent 0 · 2, p = 0.5; Opus agent 3 · 0, p = 0.25; auto 2 · 2, p = 1.0. Opus was right where Haiku or Sonnet was not in 5 outages each, and never the reverse: suggestive, but p = 0.06 on 44 outages.

Chart: [hard.jpg](../media/hard.jpg)

## How the benchmark works

**The shop.** [`sim.py`](../sim.py) is a seeded model of an online shop: frontend, catalog, cart, checkout, payment and six more, wired by a call graph. Four faults: +400 ms of network latency, a bad deploy that fails 30% of requests, CPU starved at 97%, and a memory leak. Latency and errors flow up to callers; callers log `rpc payment.Charge failed`, naming the *callee*; a network delay leaves no trace in the broken service's own logs. Each service gets its own kind and amount of noise (dense jitter, flat lines with tall spikes, slow drift, sparse samples, garbage-collection sawtooths), and it changes from outage to outage. In 1,500 simulated healthy shops, 6 raised a false alarm (0.4%).

**Hard mode** adds the decoy (never the culprit or one of its callers; a batch job pinning a CPU, or a cache warm-up filling a heap) and callers log 60% fewer complaints.

**Why the z-score ranking fails.** Ranking services by how far their metrics moved (z-score) is the standard baseline. It breaks when a victim is *quieter* than the cause: if `cart` normally has very steady latency and `cache` is noisy, a slowdown in `cache` makes `cart` look more abnormal than `cache` itself. It also cannot tell a decoy from a cause. The agent follows the call graph and the callers' logs instead.

**Where the call-graph rule fails.** The rule ([`investigate.graph_ranking`](../investigate.py)) fixes the quiet victim, because a victim explains fewer of the broken services than its cause. It fails when no caller of the cause stays abnormal: then the cause explains only itself, as the decoy does, and the decoy wins the tie when its z-score is higher. All 4 of its hard-mode misses are this case.

**Scoring.** A wrong or rejected top suspect, no submission or a failed run is a miss. "Answered alone" and "right when it answered" report the answer-or-escalate decision separately. Each method is compared with the z-score ranking and with the call-graph rule on the same outages by an exact McNemar test; Claude variants are compared with each other only once, Opus against Haiku and Sonnet in hard mode, by the same test. Every outage is reproducible from its seed.

## Open-weights models behind the same gate

Would a cheaper or open model do? Two open-weights models ran the same 176 outages behind exactly the same prompt, tools, citation check, 80% rule, blast-radius check and rollback replay, through a small adapter ([`openmodel.py`](../openmodel.py)). Write-up: [docs/open-model.md](open-model.md).

| Hard mode, 44 outages with a decoy | Cause first | Wrong answers that passed the gate | Caught by the rollback replay | Median cost |
|---|---:|---:|---:|---:|
| Sherlog on Claude Opus 5.5 | 98% | 0 | – | $0.056 |
| Sherlog on GLM-5.3 (open weights) | 91% | **0** | – | $0.071 |
| Sherlog on gpt-oss-120b (open weights) | 80% | 6 | **all 6** | $0.0027 |

- **The gate makes a strong open model safe:** GLM-5.3 gave 0 wrong answers in all 176 outages; without the gate it would have shipped 3, each held back by the 80% rule.
- **The rollback catches an overconfident one:** gpt-oss-120b named the decoy at 90–97% confidence with citations that check out, and the rollback replay caught every one of those answers.
