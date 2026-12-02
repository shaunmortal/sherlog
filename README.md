<h1 align="center">
  <a href="https://sherlog-jade.vercel.app">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="media/banner-dark.svg">
      <img src="media/banner-light.svg" alt="Sherlog: an AI on-call investigator that has to prove its answer. Open source under the MIT License." width="900">
    </picture>
  </a>
</h1>

<p align="center"><b>When an app breaks, Sherlog finds the culprit, and proves it by undoing it.</b></p>


Apps are made of small services that call each other. When one breaks, everything that depends on it turns red too, and the loudest is often only a victim: in 252 real outages, the most abnormal service was not the cause about 1 time in 5. Undo the wrong one and the outage goes on.

Sherlog sends a Claude agent to investigate with read-only tools. It must cite the tool calls behind every suspect, plain code checks them, and then the answer is **rolled back to see whether the outage stops**: in a simulated shop, and on a **real running system** in a cloud sandbox that you can break yourself, or let **Moriarty**, a villain AI, break to fool it. When it is not sure, it hands the case to a person instead of guessing. On your own stack, it takes alerts from Alertmanager, reads your Prometheus, and posts the verified culprit to Slack.

| | |
|---|---|
| **92% vs 83%** | the true cause ranked first on 252 real outages of a public benchmark, with the AI vs the same data and no AI (p = 3.0e-6); the best published method we re-ran gets 81%, without the call graph or the log text |
| **79.1% · 70.5%** | the true cause ranked first on a bank's and an ISP's production telemetry (158 and 78 injected faults), against 65.8% and 57.7% for the no-AI rule on the same data; a method trained on the bank's labelled faults gets 84% |
| **0 of 10** | rollbacks of the wrong service that stopped the outage on a real 8-service system; rolling back the true cause stopped it in 27 of 29 |
| **97%** | right when it answered on its own (208 of 214); the 38 it was unsure about went to a person |
| **$0.0024** | median cost per real outage |

**Try it:** [Break a real system](https://sherlog-jade.vercel.app/console#real) (about 2 minutes) · [Summon Moriarty](https://sherlog-jade.vercel.app/console#real) · [Watch it solve an outage](https://sherlog-jade.vercel.app/console#replay/41) (11 s, free) · [Watch it catch a wrong answer](https://sherlog-jade.vercel.app/console#replay/177) · [Run it on your stack](docs/production.md) · [What's new](CHANGELOG.md) · [Limitations](#limitations)

<p align="center">
  <a href="https://sherlog-jade.vercel.app"><img src="https://img.shields.io/badge/Story_page-sherlog--jade.vercel.app-1a2ffb?style=for-the-badge&amp;labelColor=2b2e3a" alt="The story page at sherlog-jade.vercel.app" height="36"></a>&nbsp;&nbsp;
  <a href="https://sherlog-jade.vercel.app/console"><img src="https://img.shields.io/badge/Console-break_something-2b2e3a?style=for-the-badge&amp;labelColor=1a2ffb" alt="The console: break a service" height="36"></a>&nbsp;&nbsp;
  <a href="https://sherlog-jade.vercel.app/status"><img src="https://img.shields.io/badge/Status-health_and_version-2b2e3a?style=for-the-badge&amp;labelColor=4b5060" alt="The status page" height="36"></a>
</p>

<p align="center">
  <a href="https://github.com/shaunmortal/sherlog/actions/workflows/tests.yml"><img src="https://github.com/shaunmortal/sherlog/actions/workflows/tests.yml/badge.svg" alt="Tests: the latest run of the test workflow"></a>
  <img src="https://img.shields.io/badge/axe--core-0_violations-1a2ffb" alt="axe-core: 0 violations on the story page, the console and the status page">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-2b2e3a" alt="License: MIT"></a>
</p>

<p align="center"><a href="https://youtu.be/UfL1R6MzmKQ"><picture><source media="(prefers-color-scheme: dark)" srcset="media/video-thumb-dark.jpg"><img src="media/video-thumb-light.jpg" alt="Play the demo video, 2:48. Its frame shows the shop's call graph after outage #41: the answer, cache, explains all four red services, with cart, checkout and frontend ticked." width="900"></picture></a></p>
<p align="center"><a href="https://youtu.be/UfL1R6MzmKQ"><b>▶&nbsp;Watch the 2:48 demo</b></a></p>

<p align="center"><sub>The real-outage numbers are in <a href="runs/real-benchmark/results.json"><code>runs/real-benchmark/results.json</code></a>, the production-data numbers in <a href="runs/dejavu/results.json"><code>runs/dejavu/results.json</code></a> and the controlled benchmark's in <a href="runs/evidence.json"><code>runs/evidence.json</code></a>, all recomputed from the recorded runs with no API key.</sub></p>

**Contents:** [At a glance](#at-a-glance) · [Real outages](#real-outages-a-public-benchmark) · [Real companies' data](#real-companies-production-data) · [A real running system](#a-real-running-system-with-real-rollbacks) · [Run it on your stack](#run-it-on-your-own-stack) · [Evaluate it in 5 minutes](#evaluate-it-in-5-minutes) · [See it work](#see-it-work) · [How it works](#how-it-works) · [Controlled benchmark](#the-controlled-benchmark) · [Bring your own outage](#bring-your-own-outage) · [MCP](#use-it-from-claude-mcp) · [Docs](#docs) · [Reproduce](#reproduce) · [Layout](#repository-layout) · [Limitations](#limitations) · [Built with](#built-with)

---

## At a glance

Sherlog was built from scratch, with Claude Code as an AI pair programmer and Claude Haiku, Sonnet and Opus 5.5 inside the product: the first version on Nov 14 and 15, 2026 ([how it was built](docs/how-it-was-built.md)), then everything in the [changelog](CHANGELOG.md) from Dec 1. In short:

| Area | What it does, and where to check |
|---|---|
| **Innovation and real-world&nbsp;impact** | A Claude agent investigates with read-only tools and must cite the tool calls behind each suspect. Plain code checks every citation, and a rollback tests the answer, replayed or for real. **On 252 real outages of a public benchmark it ranked the root cause first in 92%, against 80–81% for the best of six published methods re-run on the same cases (against n-sigma, case by case, 40 to 9, p = 9.3e-6) and 83% for the same inputs without the AI**, for a median $0.0024 an outage. On two real companies' production telemetry it beat the no-AI rule on the same data, 79.1% to 65.8% (a bank) and 70.5% to 57.7% (an ISP), though a method trained on the bank's labelled faults does better (84%).<br>**Check it:** [Real outages](#real-outages-a-public-benchmark) · [Real companies' data](#real-companies-production-data) · [How it works](#how-it-works) · [a caught wrong answer](https://sherlog-jade.vercel.app/console#replay/177) |
| **AI integration and responsible&nbsp;use** | The agent's tools are read-only, and it answers only when its top suspect's citations pass a plain-code check and it is at least 80% confident; anything less goes to a human. On the 252 real outages it answered 214, 208 of them right, and handed the other 38 to a human. A second agent, **Moriarty**, attacks it: it designs real outages with decoys to fool Sherlog, and plain code checks every plan is fair. The customer update it drafts names no internal services, and code flags one that does.<br>**Check it:** [How it works](#how-it-works) · [Moriarty](#a-real-running-system-with-real-rollbacks) · [the stricter verifier](CHANGELOG.md) |
| **Technical&nbsp;implementation** | Live, with a status page and a health endpoint. A chaos lab runs eight real services in a Vercel Sandbox and rolls answers back for real, in short polled requests so nothing hangs. On your stack: Alertmanager in, Prometheus read, Slack out, every verdict and the team's feedback in Postgres, limits shared through Redis. All 183 recorded investigations replay with no API key; 1,888 tests and 73 browser checks run in CI on every push, 1,285 of them re-running all 1,100 recorded runs from their seeds; a strict content security policy on every response; every real-outage number recomputes from committed records with no key; an MCP connector at `/mcp`.<br>**Check it:** [Live site](https://sherlog-jade.vercel.app) · [`/status`](https://sherlog-jade.vercel.app/status) · [Run it on your stack](docs/production.md) · [CI](https://github.com/shaunmortal/sherlog/actions/workflows/tests.yml) · [Reliability and tests](docs/quality.md) |
| **User&nbsp;experience** | A scroll story you can play: guess which service broke, then watch the agent investigate, check and roll back; break a real system and watch its charts move live, or duel Moriarty. Built to WCAG 2.2 AA, with 0 axe-core violations on the story page, the console and the status page, in both themes, at desktop and phone sizes; full keyboard use, screen-reader announcements and pausable motion.<br>**Check it:** [Story page](https://sherlog-jade.vercel.app) · [Console](https://sherlog-jade.vercel.app/console) · [Accessibility](docs/quality.md#accessibility) |

## Real outages: a public benchmark

Data: RCAEval benchmark, MIT licence, <https://huggingface.co/datasets/phamquiluan/RCAEval>

Sherlog was run on **252 held-out real outages**: three real microservice systems (12, 15 and 68 services), each broken on purpose by a known fault while its telemetry was recorded. On them, the most abnormal service was not the cause 22% of the time. Every method was scored by the benchmark's own evaluator, and six published methods were re-run on the same cases with the benchmark's own runner (RCD and the GPU-sized methods were not run). The dev/test split was frozen before the first live call, and no change came from a result on a test case.

| Method · 252 real outages | Ranked first (AC@1) | In top 3 (AC@3) | Avg@5 |
|---|---:|---:|---:|
| **Sherlog agent, auto route** (Claude Haiku 5.5, Claude Opus 5.5 when needed) | **92%** (95% CI 88–95%) | **96%** | **0.95** |
| Sherlog's own call-graph rule, no AI, the same inputs | 83% | 91% | 0.90 |
| Published baseline: multi-source n-sigma (metrics, logs, traces) | 81% | 93% | 0.91 |
| Published baseline: n-sigma (metrics) | 80% | 91% | 0.90 |
| Published baseline: BARO (metrics) | 29% | 88% | 0.77 |

AC@k: the root-cause service is among the method's first k suspects. Avg@5: the mean of AC@1 to AC@5.

**What each method reads.** The published methods read metrics (the multi-source ones also logs and traces, as series); none gets the call graph or the log text, which Sherlog reads, and system B's call graph was written by hand. Sherlog's own z-score ranking, which reads only what they read, scores 78%: the lead comes from the call graph, the logs and the agent's judgement, not from better statistics.

- **Ahead of the best published methods we re-ran, case by case.** Sherlog was right where n-sigma was wrong in 40 outages, and n-sigma right where Sherlog was wrong in 9 (exact McNemar test, p = 9.3e-6); against multi-source n-sigma, 39 and 10 (p = 3.9e-5).
- **92% vs 83% on the same inputs without the AI.** Sherlog's call-graph rule reads the same telemetry and call graph with no AI; the agent was right where the rule was wrong in 26 outages, and the reverse in 2 (p = 3.0e-6).
- **A median $0.0024 an outage**, $8.01 for all 252: Claude Haiku's answer stood in 189 cases, and Claude Opus took over in 63.
- **It answers when it is sure.** It answered 214 of the 252 on its own, 208 of them right, and handed the other 38 to a person. The 92% scores the ranking in every case, those 38 included (its first suspect was right in 25 of them); counting only the answers it gave, it was right in 208 of 252 (83%).
- **A second suite, code-level faults: not ahead here.** On the benchmark's 81 held-out cases where a faulty code change is deployed, it ranked the cause first in 79%: 53 of 54 on the 12- and 15-service systems, but 41% on the 68-service system, where n-sigma gets 78%. Overall n-sigma gets 73%, and 88% with a shorter window ([the RE3 section](docs/real-benchmark.md#a-second-suite-code-level-faults-re3)).

The protocol (blind cases, the frozen split, the deviations from the benchmark's own) and every table, by system and by fault: [docs/real-benchmark.md](docs/real-benchmark.md). `python scripts/benchmark/report.py` recomputes every number in [`runs/real-benchmark/results.json`](runs/real-benchmark/results.json) from the committed run records, with no key.

## Real companies' production data

Data: DejaVu, Li et al., ESEC/FSE 2022, <https://zenodo.org/records/6955909>, CC BY 4.0

The public benchmark comes from demo systems run in a lab. The DejaVu dataset is the production telemetry of **an ISP** (78 faults) and **a bank** (158 faults), with faults their engineers injected and labelled. Sherlog ran once on every fault, tuned on none of them.

| The true cause ranked first (AC@1) | ISP · 78 faults | Bank · 158 faults |
|---|---:|---:|
| **Sherlog, auto route** | **70.5%** | **79.1%** |
| Sherlog's call-graph rule, no AI, the same documents | 57.7% | 65.8% |
| DejaVu, as its paper reports (trained on labelled past faults) | 77%¹ | 66% |
| Random forest, as the DejaVu paper reports (trained on labelled past faults) | 73%¹ | **84%** |

¹ The paper's system A is A1 and A2 together, so not directly comparable with A1 alone.

- **Ahead of the no-AI rule, case by case:** 12 faults to 2 on the ISP (p = 0.013), 27 to 6 on the bank (p = 0.00032).
- **A method trained on the company's own labelled faults can do better:** 84% on the bank. Sherlog needs no labelled history; it reads one window of telemetry and the call graph.
- **It hands over often here:** it answered 32 of the ISP's 78 faults on its own (29 right) and 91 of the bank's 158 (83 right), and handed the rest to a person, mostly for being under 80% sure. $6.37 and $10.54 for all of them.

Method, metric choice and limits: [docs/real-company-data.md](docs/real-company-data.md). The per-fault records are in [`runs/dejavu/`](runs/dejavu).

## A real running system, with real rollbacks

Sherlog ran on a real system of 8 services, each its own OS process calling the others over HTTP under steady load, with real faults injected: slow requests, exceptions, busy CPUs and a memory leak, and in hard mode a harmless decoy at the same time. The agent investigated through the same path as `POST /api/investigate`, then its answer was **rolled back for real** while the system kept running. Details: [docs/real-system.md](docs/real-system.md).

- **The real rollback caught every wrong answer it tested.** Rolling back a service that was not the cause never stopped the alarm (0 of 10), and rolling back the true cause stopped it in 27 of 29.
- **Sherlog on Opus never answered wrong:** 26 answers on 30 real outages, all right; the hardest it handed to a person. The no-AI call-graph rule ranked the cause first in 29 of 30, one more than the agent's 28, and the auto route answered 2 hard outages wrong; the real rollback caught both.
- **Plugs into standard metrics.** One outage came the way a team running Prometheus would send it: the services' `/metrics` were scraped every 5 s and converted by [`scripts/prom_to_sherlog.py`](scripts/prom_to_sherlog.py), and Sherlog named the cause from that document alone (no Prometheus server ran; the query answers were computed from the scraped samples).
- **$1.69 for all of it.**

**Break it yourself.** The console's chaos lab starts the same eight services in a fresh Vercel Sandbox, breaks the one you pick, lets the agent investigate the recorded window and rolls its answer back on the running system, about two minutes end to end. **Summon Moriarty** instead and a villain agent (Claude Haiku) picks the service, the fault and a harmless decoy to throw Sherlog off, learning from the last duels. Plain code checks the plan is fair (the decoy can be neither the broken service nor anything that calls it), and the plan stays hidden until the end. A duel counts only a committed answer the real rollback proves: in the first duels, Moriarty's decoys pushed Sherlog under 80% and it handed over, even though its first suspect was right and rolling it back stopped the outage.

## Run it on your own stack

Point Sherlog at a real system with environment variables, no code changes:

1. **Your metrics.** A Prometheus-compatible store (Prometheus, Mimir, Thanos, VictoriaMetrics, Grafana Cloud) and one PromQL query for each of the four metrics, plus your call graph.
2. **Your alerts.** An Alertmanager webhook to `/api/hooks/alertmanager` with a shared secret. Each alert group is investigated once in 30 minutes, under a daily cap, on the 10 minutes before it.
3. **Your Slack.** The verdict, how sure it is, its blast radius, why not the others, and drafts of the ticket note and the customer update; or a clear hand-over.
4. **Your Postgres.** Every verdict is kept, and its Slack message links to a page where the team says **Right** or **Wrong**, so Sherlog's accuracy on your own outages can be read over time.

Setup, the variables and an example config: [docs/production.md](docs/production.md). The lab → investigation → real rollback → Slack → Postgres loop has run end to end on the live site; the Alertmanager and Prometheus path has run only against fakes in the tests so far.

## Evaluate it in 5 minutes

| Minute | Open | What you should see |
|---|---|---|
| 0:00–2:48 | The demo video (link above) | The whole loop: an outage, a guess, the investigation, the checks, the rollback, and the results on the controlled benchmark and on 252 real outages. |
| 2:50–3:10 | [`/console#replay/41`](https://sherlog-jade.vercel.app/console#replay/41) | A recorded outage, free, in about 11 s, or at once with **Skip to verdict**. The z-score ranking blames `cart`; the agent names `cache`, 90% sure, citing calls `c0`, `c1` and `c3`, all verified; rolling `cache` back clears all four broken services. |
| 3:10–3:25 | [`/console#replay/177`](https://sherlog-jade.vercel.app/console#replay/177) (C1 in the Replay tab) | A confident wrong answer the rollback stopped. In hard mode the Haiku agent names `cart`, the decoy, 85% sure, with its citations verified, so it goes out; rolling `cart` back leaves `frontend` abnormal and the alarm on, so the rollback does not prove it. |
| 3:25–3:40 | [Your data](https://sherlog-jade.vercel.app/console#data) → **Use** the shop sample → **Triage (no AI)**, then **Use** a custom-graph sample → **Triage** | No key needed. The alarm, the z-score ranking (`cart` first), the robust z-score (`cache` first) and the blast-radius check, which says `cache` would explain more of the outage than `cart`. The custom-graph sample brings its own call graph of six services, which replace the shop on the charts and the map. |
| 3:40–4:00 | [`docs/real-benchmark.md`](docs/real-benchmark.md), then in a clone `python scripts/benchmark/report.py` | The real outages: the protocol and every table. The script recomputes every number in [`runs/real-benchmark/results.json`](runs/real-benchmark/results.json) from the committed run records, with no key, in about 1 s, and stops if one differs from the benchmark's own evaluator. |
| 4:00–5:00 | A clone of this repository, no key | `pytest -q`: 1,888 passed and 1 skipped (the browser checks, which need a running server), in under a minute. `python bench.py --report`: every controlled-benchmark table and a fresh [`runs/evidence.json`](runs/evidence.json) from the recorded runs, with no API calls, in about 14 s. |

```bash
uv run --with-requirements requirements.txt --with pytest --with httpx pytest -q
uv run --with-requirements requirements.txt python bench.py --report
uv run --with-requirements requirements.txt python scripts/benchmark/report.py
```

## See it work

<table>
  <tr>
    <td width="50%"><img src="media/demo-trap.gif" alt="Clip from the demo, 9 seconds: a wall of eleven charts, four red. Which one broke first? The guess is cart, the service furthest from normal; it is marked a victim of the cache it calls, and the no-AI z-score ranking makes the same mistake." width="440"></td>
    <td width="50%"><img src="media/demo-proof.gif" alt="Clip from the demo, 8 seconds: the answer, cache, explains all four red services; the outage is replayed with cache rolled back and the alarm stops, while rolling back a decoy proves nothing." width="440"></td>
  </tr>
  <tr>
    <td><b>1. The trap.</b> The loudest service is a victim. A person and the classic no-AI ranking both blame it.</td>
    <td><b>2. The proof.</b> The answer must explain every red service, and rolling it back must stop the outage. A decoy can't fake that.</td>
  </tr>
  <tr>
    <td colspan="2"><img src="media/demo-console.gif" alt="Screen recording of the live console, 12 seconds: replay of outage 41. The alarm fires, the guess cart is locked in, the agent's tool calls stream into the flight log, and the verdict names cache, 90% confident, citations verified, with the rollback line: cache rolled back, the alarm stops, cart, frontend and checkout recover." width="900"></td>
  </tr>
  <tr>
    <td colspan="2"><b>3. The real console</b>, recorded from the live site: <a href="https://sherlog-jade.vercel.app/console#replay/41">replay #41</a> plays free, with no API key.</td>
  </tr>
</table>

---

## Who it is for

- **The on-call engineer facing a wall of red**, who needs the one service that broke, the tool calls that show it, and a ticket note, or a clear hand-over when the agent is not sure.
- **Teams deciding whether to trust an AI on-call agent**, who can reuse the verify-then-rollback gate and the benchmark protocol: held-out seeds, a decoy mode, no-AI baselines and paired tests.
- **People practising triage**, through the guess game: you against Claude and the no-AI z-score ranking on the same outage.

---

## What's new here

- **Answers must prove themselves.** Every suspect cites the tool calls (`c0`, `c1`, …) behind it, and plain code, not a second AI, checks that each cited call really showed that service abnormal. Only a top suspect with its citations verified, at 80% confidence or more, goes out; everything else goes to a human. A victim is abnormal too, so its citations pass: this check catches citations that do not show what they claim, and the blast-radius check and the rollback replay tell the cause from its victims. In practice the citation check rarely decides: it rejected none of the 1,091 recorded top suspects in the simulator and 1 of 252 on real outages, and 37 of the 38 real hand-overs came from the confidence rule.
  *In hard mode the Opus agent answered 29 of 44 outages on its own, all right, and handed the other 15 to a human.*
- **Proof by intervention.** After the verdict, Sherlog replays the same outage, with the same noise, and its answer rolled back. Roll back the cause and the slowness and errors stop; roll back a victim or a decoy and they carry on, so a decoy that fools every check that only looks cannot fool this one. This is possible because the shop is simulated, where rolling back the cause is exactly what clears the fault; in production the same idea is a canary rollback, which is noisier.
  *Over the recorded runs of the four single-model methods, it would have caught all 7 wrong hard-mode answers and rejected none of the 83 right ones. The 7 replay for free as C1–C7 in the console.*
- **A hard mode where the models separate.** On normal outages every Claude variant scores 100%, which says nothing. Hard mode adds a decoy: a service the fault cannot reach, with a harmless anomaly that starts with the fault.
  *Opus named the cause first in 43 of 44 and never answered wrong; Haiku answered 5 wrong, Sonnet 2. A no-AI call-graph rule names the cause in 40, but it always answers, so it is wrong in 4.*
- **You vs Claude vs the z-score ranking.** Lock in your guess before the agent answers. The scoreboard shows who was right: you, Claude, or the standard no-AI z-score ranking.
  *The z-score ranking blames a victim in 23 of 132 normal outages; the agent in none. A stronger no-AI rule, the call-graph rule, misses only 1 there; on real outages the agent beats it, 92% to 83%: see [Real outages](#real-outages-a-public-benchmark).*
- **Verifier-gated model routing.** **Auto** lets Claude Haiku go first. A fresh Opus investigation starts only when Haiku's answer fails the verifier, is under 80% sure, or another service would explain more of the outage.
  *It answered all 132 normal outages, all right, for a median $0.0015 each, calling Opus in 4.*

---

## Try it in 30 seconds

<p align="center"><a href="https://sherlog-jade.vercel.app"><img src="media/hero.jpg" alt="The Sherlog story page: the headline 'An AI on-call investigator that has to prove its answer', a line on what it does and buttons to watch outage #41 or break something, above a dark panel with the shop's eleven services in 3D, replaying outage #41. Cache, cart, frontend and checkout glow red, and cache carries the tags AI and CHECKED: its citations check out and it explains all 4 broken services. Click to open the live site." width="900"></a></p>

1. **Guess.** On the [story page](https://sherlog-jade.vercel.app), scroll to the wall of red and pick the service you think broke. It shows the cause and which ones were only victims.
2. **Break a service.** In the [console](https://sherlog-jade.vercel.app/console), pick a service, a fault and who investigates, press **Break it live**, then lock in your guess on the map while Claude works. Or replay [outage #41](https://sherlog-jade.vercel.app/console#replay/41) for free: the z-score ranking blames `cart`, the agent names `cache`, and rolling `cache` back clears all four broken services.
3. **Break a real system.** In the console's **Live** tab, scroll to **Or break a real system**: pick a service, or press **Summon Moriarty** and let a villain AI choose. Eight real services start in a cloud sandbox, Claude investigates, and its answer is rolled back for real. About two minutes.
4. **Bring your own outage.** In the console's **Your data** tab, press **Use** the shop sample, then **Triage (no AI)**. The alarm, the z-score and robust z-score rankings and the blast-radius check run on it, with no API key. **Investigate with Claude** runs the agent on it. Your own system does not have to look like the shop: an upload can bring its own call graph, as the custom-graph sample does.

<table>
  <tr>
    <td width="50%"><img src="media/wall.jpg" alt="One broken service, a wall of red: eleven latency charts, four of them red. The reader guessed cart, which is marked a victim; cache is marked the cause, and the line below says the classic no-AI ranking blamed cart too."></td>
    <td width="50%"><img src="media/stage.jpg" alt="How it works, step 3 of 5: code checks each suspect's cited calls and marks the citations of cache, cart and checkout checked, since victims pass that too; the blast-radius line and a small map then show that cache explains all 4 abnormal services."></td>
  </tr>
  <tr>
    <td><em>A wall of red: pick the one that broke, then see which were victims.</em></td>
    <td><em>A pinned stage walks through the alarm, the investigation, the verifier, the verdict and the rollback.</em></td>
  </tr>
</table>

---

## How it works

```mermaid
flowchart LR
    S[Simulated shop<br/>11 services · metrics + logs] --> A[Alarm<br/>z-score detector, no AI]
    A -- top anomalies --> G[Claude agent<br/>Haiku, Sonnet or Opus<br/>read-only tools]
    G -- up to 5 suspects,<br/>each citing call ids --> V[Verifier<br/>checks citations]
    V -- citations verified +<br/>at least 80% confident --> H[Answer<br/>ticket note + customer update]
    V -- auto route: Haiku's citations unverified,<br/>unsure, or another service explains more --> O[Claude Opus<br/>fresh investigation]
    O --> V
    V -- otherwise --> E[Escalate to a human]
    H --> B[Blast radius<br/>does it explain every broken service?]
    H --> R[Rollback replay<br/>does the outage stop?]
```

1. **Detect.** The alarm fires when a metric stays 4σ above its normal level for 15 seconds. It is deliberately not AI, so what the AI adds can be measured on its own.
2. **Investigate.** The agent starts from the top anomalies and works through at most 8 rounds of read-only tools (`get_metric`, `get_logs`, `get_dependencies`), then submits up to five suspects, each with a fault type, one sentence of reasoning, a confidence and the ids of the tool calls that support it. It is never told what broke.
3. **Verify.** Every tool call records which services its result showed abnormal (z ≥ 3, or at least two warning lines implicating the service). A suspect is accepted only if a call it cites really showed it abnormal. A `get_dependencies` call is evidence only for the service it was asked about, never for the neighbours it lists, so one call cannot vouch for a cause and all its victims at once. This checks the citations, not the answer: a victim is abnormal too, so its citations pass, and step 5's checks are what tell it from the cause.
4. **Answer, or hand over.** If suspect #1's citations are verified and it is at least 80% confident, Sherlog answers and drafts the ticket note and the customer update. Anything less goes to a human; on the auto route, a doubtful Haiku answer goes to a fresh Opus investigation first.
5. **Check the answer.** The **blast-radius check** asks whether the answer explains every service that stayed abnormal: each must be the answer or one of its callers, and only slowness and failures travel to callers. The **rollback replay** re-runs the outage from its seed with the answer rolled back and reports whether the alarm stops and which services recover. In hard mode the decoy's harmless CPU or memory anomaly can keep the alarm on, so the replay also counts as proof when every latency and error alarm ends. Both results are shown next to the verdict and neither changes it, with one exception: on the auto route, a Haiku answer that another service would explain better goes to Opus first.

<p align="center"><img src="media/console.jpg" alt="The console after replaying outage 41, its header reading MODE replay. Its stats lead with the real outages: 92% cause first on 252 held-out outages, 81% for the best published method, $0.0024 a real outage. Below: telemetry for all eleven services with the alarm marked, the flight log of the agent's tool calls c0 to c4, the scoreboard (you guessed cart, wrong; the Sherlog agent said cache, right; the z-score ranking said cart, wrong), the verdict with root cause cache at 90% confidence and its citations verified, the blast-radius line, the rollback line (with cache rolled back the alarm stops, and cart, frontend and checkout recover), and the service map tagged YOU, AI and CULPRIT." width="900"></p>
<p align="center"><em>Outage #41 in the console: the slowdown in <code>cache</code> makes cart, checkout and frontend look broken too. The z-score ranking blames <code>cart</code>; the agent names <code>cache</code>, and rolling <code>cache</code> back clears the outage.</em></p>

---

## The controlled benchmark

A simulated shop where every outage replays from its seed, which gives two things real data cannot: a decoy mode, and the rollback replay. **132 normal outages** and **44 hard-mode outages** with a decoy; none were looked at while the prompt and tools were built. "Cause first" means the true cause was ranked first *and* its citations were verified; every figure is in [`runs/evidence.json`](runs/evidence.json).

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

- **Opus never answered wrong:** it named the cause first in 43 of 44 hard outages, answered 29 on its own, all right, and handed the other 15 to a human.
- **The rollback replay caught every wrong answer:** over the recorded runs, all 7 wrong hard-mode answers (5 from Haiku, 2 from Sonnet), rejecting none of the 83 right ones. They replay for free as C1–C7 in the console.
- **The gate also works for open-weights models:** GLM-5.3 gave 0 wrong answers in 176 outages; gpt-oss-120b named the decoy 6 times, confidently, and the rollback caught all 6.

Every table, the intervals, the rollback-as-gate what-if and the open-weights comparison: [docs/controlled-benchmark.md](docs/controlled-benchmark.md).

## Bring your own outage

Real telemetry from your own system: 10 minutes of the 4 metrics for each service (or, through the API, up to 10 metrics of your own, each service sending some of them), plus optional log lines, and your call graph in `calls`, from 2 to 80 services under their own names:

```json
"calls": {"gateway": ["auth", "orders"], "orders": ["inventory", "payments"], "inventory": ["postgres"],
          "auth": [], "payments": [], "postgres": []}
```

The alarm, both rankings, the call-graph rule, the blast-radius check and the agent's tools and prompt then work on your services, not the shop's. Leave `calls` out and the services are the shop's 11, each of yours mapped onto one by the job it does. `POST /api/triage` runs the alarm, the z-score and robust z-score rankings and the blast-radius check, with no AI and no key. `POST /api/investigate` runs the agent and streams the same events as a live break, without the truth reveal, since nobody knows the culprit. `GET /api/sample-incident` gives a sample to start from, `?graph=custom` one with its own call graph, and [`scripts/prom_to_sherlog.py`](scripts/prom_to_sherlog.py) converts Prometheus range queries, with `--calls calls.json` for your graph. In one live check of the custom-graph sample, the Haiku agent named its true cause, `postgres`, 85% sure, with its citations verified, for about $0.002: one run, not a benchmark. Uploads get no rollback test. Format, checks and limits: [docs/bring-your-own.md](docs/bring-your-own.md).

## Use it from Claude (MCP)

Sherlog is also an MCP server, free and read-only, with no key. Bring your own Claude: it investigates an outage with the agent's own read-only tools, and Sherlog's code checks its answer as it checks the agent's: every cited call re-run, the 80% rule, the blast radius and the rollback replay.

```bash
claude mcp add --transport http sherlog https://sherlog-jade.vercel.app/mcp
```

Then type `/mcp__sherlog__investigate_outage 41` in Claude Code. Investigation tools: `top_anomalies`, `get_metric`, `get_logs`, `get_dependencies`, then `check_answer` (ship, or hand to a human) and `reveal_truth` to score the run. The others list and open the recorded investigations (`list_recorded_outages`, `get_recorded_verdict`), triage telemetry with the no-AI checks (`triage_incident`, `sample_incident`) and report the benchmark (`benchmark_summary`). **Tried with a real model:** on the live server, Claude Haiku 5.5 investigated #41 in 11 calls, named `cache`, and `check_answer` verified it and said ship; `reveal_truth` agreed, for $0.0067 ([`scripts/claude_over_mcp.py`](scripts/claude_over_mcp.py)). [`docs/mcp.md`](docs/mcp.md) has a walkthrough of outage #41; [`/llms.txt`](https://sherlog-jade.vercel.app/llms.txt) is a map of the project for AI tools.

## Docs

The docs are on the site, rendered by the server from this repository's markdown: **[sherlog-jade.vercel.app/guide](https://sherlog-jade.vercel.app/guide)**.

| Page | What it covers |
|---|---|
| [How it works](https://sherlog-jade.vercel.app/guide/how-it-works) | The alarm, the agent and its read-only tools, the citation verifier, the 80% rule, the blast radius and the rollback replay |
| [Real outages](https://sherlog-jade.vercel.app/guide/real-benchmark) | 252 held-out real outages of a public benchmark: the protocol and every table |
| [Real companies' data](https://sherlog-jade.vercel.app/guide/real-company-data) | An ISP's and a bank's production telemetry: results, the paper's trained methods, and how the documents were made |
| [A real running system](https://sherlog-jade.vercel.app/guide/real-system) | 30 outages on eight real services, with real faults and real rollbacks |
| [Run it on your stack](https://sherlog-jade.vercel.app/guide/production) | Prometheus, Alertmanager, Slack and Postgres: the variables, an example config, and what has been tested |
| [Controlled benchmark](https://sherlog-jade.vercel.app/guide/controlled-benchmark) | Decoy mode, the rollback replay, every table with intervals, and open-weights models behind the same gate |
| [MCP connector](https://sherlog-jade.vercel.app/guide/mcp) | Connect, investigate an outage with your own Claude, every tool with an example |
| [Bring your own outage](https://sherlog-jade.vercel.app/guide/bring-your-own) | The upload format, what is checked, a converter for metric range-query exports |
| [Open-weights models](https://sherlog-jade.vercel.app/guide/open-model) | Two open-weights models behind the same gate |
| [Reproducibility](https://sherlog-jade.vercel.app/guide/reproducibility) | Every recorded run re-run from its seed, and a mutation check |
| [Accessibility, reliability and tests](https://sherlog-jade.vercel.app/guide/quality) | WCAG 2.2 AA and how it was measured, the reliability measures, and every test file |
| [How it was built](https://sherlog-jade.vercel.app/guide/how-it-was-built) | A dated log of the first two days |

Also: the [API reference](https://sherlog-jade.vercel.app/reference), built from the server's own schema; [Swagger UI](https://sherlog-jade.vercel.app/docs) to try each route; and [llms.txt](https://sherlog-jade.vercel.app/llms.txt).

## Reproduce

Requires Python 3.12 or newer (CI runs 3.12) and uv.

```bash
uv venv --python 3.13 && uv pip install -r requirements.txt
cp .env.example .env                                  # then put your Anthropic API key in .env
uv run --env-file .env uvicorn app:app --reload       # http://localhost:8000 (story), /console, /status
uv run --with-requirements requirements.txt --with pytest --with httpx pytest -q   # 1,888 tests
```

Without an API key everything except live runs works: replays, the Evidence view, triage. `SHERLOG_CHAOS=on SHERLOG_CHAOS_LAB=local` runs the chaos lab on your own machine.

**Every number.** Each run, with every tool call and the model's reasoning, is recorded in [`runs/`](runs).

```bash
uv run python bench.py --report      # the controlled benchmark's tables and a fresh runs/evidence.json
uv run --with-requirements requirements.txt python scripts/benchmark/report.py   # runs/real-benchmark/results.json
python -I scripts/dejavu/score.py summary runs/dejavu                             # runs/dejavu/results.json
```

Recording new runs, the data downloads and the baselines: [docs/real-benchmark.md](docs/real-benchmark.md#reproduce), [docs/real-company-data.md](docs/real-company-data.md) and [docs/controlled-benchmark.md](docs/controlled-benchmark.md).

**Deploy.** `vercel env add ANTHROPIC_API_KEY production`, then `vercel --prod`; FastAPI in `app.py` is detected automatically. With Upstash Redis (Vercel Marketplace) the live-run limits are shared by every instance; without it they are per instance. Either way, set a monthly spend limit on the key. The production variables are in [docs/production.md](docs/production.md).

## Repository layout

| Path | What it holds |
|---|---|
| [`investigate.py`](investigate.py) | The tools, the agent loop, the verifier, the blast-radius check, the call-graph rule, the rollback check and the auto route |
| [`app.py`](app.py) | FastAPI: the pages, live investigations, replays, uploads, the chaos lab and Moriarty, the alert hook, the incident pages, health and limits |
| [`sim.py`](sim.py), [`bench.py`](bench.py) | The seeded shop and the controlled benchmark |
| [`byo.py`](byo.py) | Bring your own outage: the `sherlog-incident/1` format, its checks, triage and the samples |
| [`connect.py`](connect.py), [`promdoc.py`](promdoc.py), [`alerts.py`](alerts.py), [`notify.py`](notify.py), [`history.py`](history.py) | Your stack: the Prometheus connector, Alertmanager payloads and the Slack message, Slack and Redis, the incident history |
| [`chaoslab.py`](chaoslab.py), [`moriarty.py`](moriarty.py), [`testbed/`](testbed) | The chaos lab on Vercel Sandbox, the villain agent, and the real eight-service system |
| [`static/`](static) | The story page, the console, the status page and the docs pages' template |
| [`runs/`](runs) | Every recorded investigation; `evidence.json`, the real benchmark's and the production data's results |
| [`scripts/benchmark/`](scripts/benchmark), [`scripts/dejavu/`](scripts/dejavu) | Converters, runners and scorers for the public benchmark and the companies' data |
| [`docs/`](docs) | The docs pages, also served at `/guide` |
| [`test_core.py`](test_core.py), [`tests/`](tests), [`.github/workflows/`](.github/workflows) | The tests, the CI workflow and the uptime check |

## Limitations

- **The controlled shop is ours.** We wrote the simulator, its faults and its logs, so it is easier than production: a no-AI call-graph rule ranks the cause first in 40 of 44 hard outages there.
- **The rollback replay holds by construction in the simulator,** where rolling back the cause removes the fault. Uploads, alerts and both real datasets get no rollback. Real rollbacks run only on our 8-process test system and in the chaos lab: rolling back the true cause stopped the alarm in 27 of 29, any other service in 0 of 10.
- **The citation check is weak on its own.** It confirms that a cited tool call showed the suspect abnormal, which victims and decoys pass too. It rejected 0 of 1,091 recorded top suspects in the simulator and 1 of 252 on real outages; 37 of the 38 real hand-overs came from the model's own confidence.
- **The real-outage lead needs the call graph and the logs.** The published methods read neither; on what they read, Sherlog's own ranking scores 78% against n-sigma's 80%. System B's call graph was written by hand. Six published methods were re-run, not all of them.
- **92% scores the ranking, hand-overs included.** Counting only the answers it gave, Sherlog was right in 208 of 252 (83%).
- **Code-level faults: not ahead.** 79% overall, 41% on the 68-service system, where n-sigma gets 78%.
- **One run per case.** Opus alone ran on only 14 cases of the public suite. Its split was frozen in commits of the original history, since squashed into one public commit, so the timing is self-attested. Public cases may be in a model's training data.
- **On real companies' data, trained methods can do better.** A random forest trained on the bank's labelled faults ranks the cause first in 84%, Sherlog 79.1%; Sherlog also handed over often there (46 of 78 and 67 of 158).
- **Uploaded log text reaches the model**, and two log lines naming a service count as evidence for it, so a crafted upload can steer its own verdict. The log text now reaches the agent fenced as data, with an instruction to ignore anything in it that says what to answer; a fence lowers that risk but does not remove it. The tools are read-only and the verdict goes only to the uploader.
- **The ticket note and customer update are model-written drafts.** A person should read them before they are sent. Plain code flags a customer update that names a service as a system ("the cart service"), a link or an email address: 1 of the 183 recorded updates.
- **Your stack: new, and not yet run against a real Prometheus.** The lab → Slack → Postgres loop ran end to end on the live site; the alert hook and the Prometheus queries are tested only against fakes. A hand-over is a Slack message; nothing pages anyone. Sherlog never rolls back anything in your system, and there are no user accounts: anyone with a Slack link can give feedback.
- **Moriarty's duels are few, and its plans are limited:** one fault and at most one decoy on our eight-service system.

## Built with

Python, FastAPI and the Anthropic Python SDK, with Claude Haiku 5.5, Sonnet 5.5 and Opus 5.5 (tool use, adaptive thinking, strict tool schemas); vanilla JavaScript, canvas and SVG; three.js (MIT) for the 3D call graph, the ribbon and the liquid surface; the Geist and Geist Mono fonts (SIL Open Font License); pytest, Playwright and axe-core for the tests and audits; deployed on Vercel, with Vercel Sandbox for the chaos lab, Upstash Redis, Neon Postgres (psycopg) and Slack incoming webhooks. GLM-5.3 and gpt-oss-120b (open weights), served by the Fireworks AI API, for the open-model comparison. Developed with Claude Code as an AI pair programmer.

**AI use.** Claude Code wrote and tested code under our direction, several features at once in separate agent worktrees. Claude Haiku 5.5, Sonnet 5.5 and Opus 5.5 power the investigator, and every recorded investigation in [`runs/`](runs) is theirs; Claude Haiku 5.5 is also Moriarty. The verifier, the blast-radius check, the call-graph rule, the rollback check and Moriarty's fairness rule are plain code, with no AI.

## License

Written from scratch. [MIT License](LICENSE).
