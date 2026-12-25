<h1 align="center">
  <a href="https://sherlog-jade.vercel.app">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="media/banner-dark.svg">
      <img src="media/banner-light.svg" alt="Sherlog: an AI on-call investigator that has to prove its answer. Open source under the MIT License." width="900">
    </picture>
  </a>
</h1>

<p align="center"><b>When an app breaks, Sherlog finds the culprit, checks the evidence in code, and in a live lab proves it by undoing it.</b></p>

**Who it helps.** When a shopping, banking or delivery app goes down, every customer waits while one person on call
guesses which of the dozens of services behind it broke. The loudest one is often only a victim: in 252 benchmark
outages, the most abnormal service was not the cause about 1 time in 5, and undoing the wrong one leaves the outage
running. Big companies have reliability teams for this; most small teams have one tired developer and a wall of red
charts.

**What it gives them.** A Claude agent investigates with read-only tools and must cite the tool calls behind every
suspect; plain code checks them. Then the answer is **rolled back to see whether the outage stops**. The person on
call gets the cause, whether customers feel it and since when, the deploy to roll back, a Slack report and an
incident report ready to paste. When Sherlog is
not sure, it says so and leaves the call to them.

**What is new.** Most root-cause tools, including every published method we re-ran, stop at a ranked list and
leave a person to trust it. Sherlog treats its answer as a claim to test: code checks its evidence, an AI adversary
(Moriarty) designs outages to fool it, the answer is undone in the lab to see whether the outage stops, and below 80%
confidence it hands the case to a person (when it did answer, it was right 97% of the time). What the AI adds is
measured: 92% against 83% for our own no-AI rule on the same 252 held-out outages (p = 3.0e-6).

| | |
|---|---|
| **92%** | the true cause ranked first on 252 outages of a public benchmark, faults injected into running microservice systems. The best published method we re-ran gets 81% |
| **84% · 80%** | the same on two harder Kubernetes benchmarks (OPS-Lite, RCABench). The best published numbers, computed on other inputs, are 35% and 37%; n-sigma re-run on the same inputs gets 46% and 23% |
| **0 of 10** | wrong rollbacks that stopped the outage on a real 8-service system. The true cause stopped it 27 times in 29 |
| **79%** | on a bank's production telemetry (faults its engineers injected and labelled), with no training on them. A model trained on the bank's own labelled faults gets 84% |
| **$0.0024** | median cost per benchmark outage (mean $0.032: Claude Opus took over in 63 of 252) |

**Try it:** [Break a real system](https://sherlog-jade.vercel.app/console#real) (about 2 minutes) ·
[Watch it solve an outage](https://sherlog-jade.vercel.app/console#replay/41) (11 s, free) ·
[Watch it catch a wrong answer](https://sherlog-jade.vercel.app/console#replay/177) ·
[Sherlog for Jira](#in-jira) · [Run it on your stack](docs/production.md) · [Limitations](#limitations)

<p align="center">
  <a href="https://sherlog-jade.vercel.app"><img src="https://img.shields.io/badge/Story_page-sherlog--jade.vercel.app-1a2ffb?style=for-the-badge&amp;labelColor=2b2e3a" alt="The story page at sherlog-jade.vercel.app" height="36"></a>&nbsp;&nbsp;
  <a href="https://sherlog-jade.vercel.app/console"><img src="https://img.shields.io/badge/Console-break_something-2b2e3a?style=for-the-badge&amp;labelColor=1a2ffb" alt="The console: break a service" height="36"></a>&nbsp;&nbsp;
  <a href="https://sherlog-jade.vercel.app/status"><img src="https://img.shields.io/badge/Status-health_and_version-2b2e3a?style=for-the-badge&amp;labelColor=4b5060" alt="The status page" height="36"></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/axe--core-0_violations-1a2ffb" alt="axe-core: 0 violations on the story page, the console and the status page">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-2b2e3a" alt="License: MIT"></a>
</p>

<p align="center"><a href="https://youtu.be/UjHROs42kRc"><picture><source media="(prefers-color-scheme: dark)" srcset="media/video-thumb-dark.jpg"><img src="media/video-thumb-light.jpg" alt="Play the demo video, 2:53. Its frame shows the shop's call graph after outage #41: the answer, cache, explains all four red services, with cart, checkout and frontend ticked." width="900"></picture></a></p>
<p align="center"><a href="https://youtu.be/UjHROs42kRc"><b>▶&nbsp;Watch the 2:53 demo</b></a></p>

**Contents:** [At a glance](#at-a-glance) · [Results](#results) · [A real running system](#a-real-running-system) ·
[In Jira](#in-jira) · [Your stack](#run-it-on-your-own-stack) · [Evaluate it in 5 minutes](#evaluate-it-in-5-minutes) ·
[How it works](#how-it-works) · [More](#more) · [Reproduce](#reproduce) · [Limitations](#limitations)

---

## At a glance

| Area | In short | Check it |
|---|---|---|
| **Innovation** | An AI answer must prove itself: checked citations, then a rollback that has to stop the outage. A villain AI, **Moriarty**, designs outages with decoys to fool it. **What changed?** clears or flags every recent deploy from the evidence, so the last deploy is checked, not blamed | [How it works](#how-it-works) · [a caught wrong answer](https://sherlog-jade.vercel.app/console#replay/177) |
| **Real-world impact** | For the one person on call when an app is down: a checked cause, whether customers feel it and since when, the deploy to roll back, a Slack report and an incident report. Ahead of published methods on four public benchmarks; on two companies' production data, within 7 points of methods trained on their labelled faults. Runs on your Prometheus, Alertmanager and Slack, and inside Jira | [Results](#results) · [In Jira](#in-jira) |
| **Responsible AI** | Read-only tools. It answers only at 80% confidence or more with checked citations, otherwise a person decides. When it answered on its own, it was right 97% of the time (208 of 214) | [Limitations](#limitations) · [try to fool it](https://sherlog-jade.vercel.app/console#shield) |
| **Technical** | Live site, a chaos lab on Vercel Sandbox, 2,051 test cases (426 test functions), and every number recomputed from committed records with no API key | [Live site](https://sherlog-jade.vercel.app) · [Reproduce](#reproduce) |
| **User experience** | Guess which service broke, then watch the agent investigate and roll back. WCAG 2.2 AA, 0 axe-core violations, keyboard and screen reader | [Story page](https://sherlog-jade.vercel.app) · [Accessibility](docs/quality.md#accessibility) |

Built from scratch with Claude Code, with Claude Haiku, Sonnet and Opus 5.5 inside the product
([how it was built](docs/how-it-was-built.md), [changelog](CHANGELOG.md)).

## Results

Every test set below was held out, and its dev/test split frozen before the first live run. "Ranked first" means the
true cause was the method's first suspect, scored by each benchmark's own evaluator.

### 252 outages of a public benchmark: faults injected into running systems

Data: RCAEval benchmark, MIT licence, <https://huggingface.co/datasets/phamquiluan/RCAEval>

Three real microservice systems (12, 15 and 68 services), each broken on purpose by a known fault. Six published
methods were re-run on the same cases with the benchmark's own runner.

| Method · 252 benchmark outages | Ranked first |
|---|---:|
| **Sherlog** (Claude Haiku 5.5, Claude Opus 5.5 when needed) | **92%** |
| Sherlog's own call-graph rule, no AI, the same inputs | 83% |
| Published: multi-source n-sigma (metrics, logs, traces) | 81% |
| Published: n-sigma (metrics) | 80% |
| Published: BARO (metrics) | 29% |

- **Ahead of n-sigma case by case:** right where it was wrong in 40 outages, and the reverse in 9 (p = 9.3e-6).
- **The AI matters, not just the call graph:** right where the no-AI rule was wrong in 26 outages, the reverse in 2
  (p = 3.0e-6).
- **The design matters, not just the model:** the same model with a code sandbox and the same telemetry scored 86%;
  Sherlog was right where it was wrong 22 times, the reverse 5 (p = 0.0015).
- **A median $0.0024 per outage, a mean $0.032.** It answered 214 on its own (208 right) and handed 38 to a person.

### Harder suites and real companies' data

| Held-out test set | Sherlog | Best published | Same model, general agent¹ |
|---|---:|---:|---:|
| OPS-Lite: Kubernetes, 261 test cases | **84.3%** | 35.0% | 75.4% |
| RCABench (FSE 2026): Kubernetes, 152 test cases | **79.6%** | 37% (52.6% in a later re-run) | 74.3% |
| A bank's production telemetry: 158 faults (DejaVu) | **79.1%** | 84% (a random forest trained on the bank's labelled faults) | – |
| An ISP's production telemetry: 78 faults (DejaVu) | **70.5%** | 77%² (DejaVu, trained) | – |

¹ Claude Haiku 5.5 with a code sandbox and the same telemetry, without Sherlog's design. On OPS-Lite, Sherlog was
right where it was wrong 23 times, the reverse 7 (p = 0.0052); on RCABench 14 times, the reverse 7 (p = 0.19, so
not shown beyond chance).
² Its paper's system A is A1 and A2 together, so it is not directly comparable.

- **Where it is not ahead:** the bank's own trained random forest (84%), and RE3, code-level faults: 79% overall and
  41% on the 68-service system, where n-sigma gets 78%.
- On the Kubernetes suites the published numbers were computed on other inputs, so they are quoted, not paired;
  n-sigma run on the same inputs scores 45.7% and 23.4%.

Protocols and every table: [benchmark outages](docs/real-benchmark.md) · [companies' data](docs/real-company-data.md).
`python scripts/benchmark/report.py` and `python scripts/benchmark/study.py ops|fse` recompute the numbers from
the committed records, with no key.

## A real running system

Sherlog ran on 8 real services, each its own process, under steady load, with real faults injected. Its answer was
**rolled back for real** while the system kept running.
- Rolling back a service that was not the cause never stopped the alarm (0 of 10).
- Rolling back the true cause stopped it in 27 of 29.
- Naming the cause, the agent was not ahead here: right first in 28 of 30, and Sherlog's own no-AI call-graph rule
  in 29 of 30. On 8 services with a known call graph, the rule alone is hard to beat.
- On a shop we did not build, the OpenTelemetry Demo read through a real Prometheus: 8 faults from its own flags,
  run twice. On a quiet laptop the agent was right on 6, wrong on 1, and handed 1 to a person with the right service
  first; the no-AI call-graph rule was right on 7. On a laptop busy with other work, noise set the alarm off before
  slow faults showed, and the agent was right on 4, wrong on 3
  ([details](docs/real-system.md#a-system-we-did-not-build-the-opentelemetry-demo-15-december-2026)).

[Details](docs/real-system.md).

**Break it yourself.** The console's chaos lab starts the same eight services in a fresh Vercel Sandbox, breaks the
one you pick, lets the agent investigate, and rolls its answer back, in about two minutes. Or **Summon Moriarty**: a
villain agent picks the service, the fault and a harmless decoy to throw Sherlog off. Plain code checks that its plan
is fair.

<table>
  <tr>
    <td width="50%"><img src="media/demo-trap.gif" alt="Clip from the demo, 9 seconds: a wall of eleven charts, four red. Which one broke first? The guess is cart, the service furthest from normal; it is marked a victim of the cache it calls, and the no-AI z-score ranking makes the same mistake." width="440"></td>
    <td width="50%"><img src="media/demo-proof.gif" alt="Clip from the demo, 8 seconds: the answer, cache, explains all four red services; the outage is replayed with cache rolled back and the alarm stops, while rolling back a decoy proves nothing." width="440"></td>
  </tr>
  <tr>
    <td><b>The trap.</b> The loudest service is a victim. A person and the classic no-AI ranking both blame it.</td>
    <td><b>The proof.</b> The answer must explain every red service, and rolling it back must stop the outage.</td>
  </tr>
</table>

## In Jira

**[Sherlog for Jira](https://github.com/shaunmortal/sherlog-for-jira)** is an Atlassian Forge app built on the same
engine:
- A new Incident is investigated by itself from the team's monitoring, **inside Atlassian, on Atlassian-hosted Claude**.
- The verdict is posted as an internal comment.
- A rollback request is filed as a linked Change, and **Verify the fix** reads the monitoring again.
- A post-incident review is written to Confluence.
- A Rovo agent answers "What caused this incident?".

## Run it on your own stack

Environment variables only, no code changes ([setup](docs/production.md)):
1. **Your metrics.** Any Prometheus-compatible store.
2. **Your alerts.** An Alertmanager webhook.
3. **Your Slack.** The verdict, or a clear hand-over.
4. **Your Postgres.** Every verdict, and the team's **Right** / **Wrong**.

The lab → investigation → rollback → Slack → Postgres loop has run end to end on the live site. Here, the
Alertmanager and Prometheus path has run only against fakes in the tests; the Jira app has connected to a real
Prometheus server.

## Evaluate it in 5 minutes

| Minute | Open | What you should see |
|---|---|---|
| 0:00–2:53 | The demo video (above) | The whole loop, and the results |
| 2:50–3:10 | [`/console#replay/41`](https://sherlog-jade.vercel.app/console#replay/41) | Free, 11 s. The z-score ranking blames `cart`; the agent names `cache`, citations verified; rolling `cache` back clears all four broken services |
| 3:10–3:25 | [`/console#replay/177`](https://sherlog-jade.vercel.app/console#replay/177) | A confident wrong answer (`cart`, the decoy) that the rollback does not prove |
| 3:25–5:00 | A clone, no key | `pytest -q` (2,051 test cases), then `python scripts/benchmark/report.py`: every benchmark number recomputed in about 1 s |

## How it works

```mermaid
flowchart LR
    S[Telemetry<br/>metrics + logs] --> A[Alarm<br/>no AI]
    A --> G[Claude agent<br/>read-only tools]
    G -- suspects citing<br/>tool calls --> V[Verifier<br/>plain code]
    V -- verified, ≥80% sure --> H[Answer]
    V -- Haiku unsure --> O[Claude Opus<br/>fresh look]
    O --> V
    V -- otherwise --> E[A person decides]
    H --> R[Rollback<br/>does the outage stop?]
```

1. **Detect.** A plain z-score alarm, deliberately not AI, so what the AI adds can be measured.
2. **Investigate.** Claude Haiku works through up to 8 rounds of read-only tools and submits suspects, each citing
   the tool calls behind it. It is never told what broke. Log lines worded to steer it are removed first, and the
   answer says someone tried.
3. **Verify.** Plain code checks every citation, and asks whether the answer explains every broken service.
4. **Answer, or hand over.** It answers only at 80% confidence or more with verified citations. A doubtful Haiku
   answer goes to a fresh Claude Opus investigation first.
5. **Prove.** The answer is rolled back: replayed in the simulator, or for real in the chaos lab.

[The full design](https://sherlog-jade.vercel.app/guide/how-it-works).

## More

- **[Controlled benchmark](docs/controlled-benchmark.md).** A seeded shop with a decoy mode: Opus named the cause
  first in 43 of 44 hard outages and never answered wrong. The rollback replay caught all 7 wrong answers of the
  other models.
- **[Bring your own outage](docs/bring-your-own.md).** Upload 10 minutes of your telemetry and your call graph; the
  no-AI triage needs no key.
- **[MCP](docs/mcp.md).** `claude mcp add --transport http sherlog https://sherlog-jade.vercel.app/mcp`: investigate
  with your own Claude, checked by Sherlog's code.
- **[Docs](https://sherlog-jade.vercel.app/guide)** · [API reference](https://sherlog-jade.vercel.app/reference) ·
  [llms.txt](https://sherlog-jade.vercel.app/llms.txt).

## Reproduce

```bash
uv venv --python 3.13 && uv pip install -r requirements.txt
cp .env.example .env                                  # then put your Anthropic API key in .env
uv run --env-file .env uvicorn app:app --reload       # http://localhost:8000
uv run --with-requirements requirements.txt --with pytest --with httpx pytest -q
uv run --with-requirements requirements.txt python scripts/benchmark/report.py
```

Without a key, everything except live runs works. Every run is recorded in [`runs/`](runs).

## Limitations

- **The citation check is weak on its own.** Victims pass it too. 37 of the 38 hand-overs on benchmark outages came from
  the confidence rule, and the rollback is what tells the cause from its victims.
- **92% scores the ranking, hand-overs included.** Counting only the answers it gave: 208 of 252 (83%).
- **The lead needs the call graph and the logs.** On what the published methods read, Sherlog's own ranking scores
  78% against n-sigma's 80%.
- **Trained methods can do better** on a company's own labelled history (84% on the bank).
- **Rollbacks are proven only in the simulator and our lab**, not on uploads or the real datasets.
- **One run per case.** The Kubernetes suites ran on a random part of each test set, because of a budget.
- **Drafts are drafts.** The ticket note and the customer update are model-written; a person should read them.
- **Text planted in the logs can still reach the model.** Lines worded to steer it are removed, but on 100 such lines
  it was never tuned on, the check caught 30 (and 1 of 100 ordinary lines; 0 of 53 million real ones). Blame worded
  as an ordinary error passes. Planted in the worst place on 252 benchmark outages, it was named the cause 5 times,
  4 with the check off ([details](docs/real-benchmark.md#text-written-into-the-logs-to-steer-the-investigation-1415-december-2026)).
- **Your stack:** Sherlog never rolls anything back in your system, and nothing pages anyone.

## Built with

Python, FastAPI and the Anthropic SDK, with Claude Haiku 5.5, Sonnet 5.5 and Opus 5.5. Vanilla JavaScript and
three.js. pytest, Playwright and axe-core. Deployed on Vercel, with Vercel Sandbox, Upstash Redis, Neon Postgres and
Slack. Built with Claude Code as an AI pair programmer.

**AI use.** Claude Code wrote and tested code under our direction. Claude powers the investigator and Moriarty. The
verifier, the blast-radius check, the call-graph rule, the rollback check and Moriarty's fairness rule are plain
code, with no AI.

## License

Written from scratch. [MIT License](LICENSE).
