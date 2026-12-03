# What's new since 1 December 2026

Sherlog's first version was built on 14–15 November 2026. This file logs what was added from 1 December 2026.
The rest is described in the [README](README.md).

## What's new

### 1. A stricter verifier, with no loss of accuracy

**Before:** a `get_dependencies` call counted as evidence for the service asked about *and* every abnormal
neighbour it listed. One dependencies call could verify a cause and all of its victims at once.

**Now:** a `get_dependencies` call is evidence only for the service it was asked about
([`investigate.py`](investigate.py), `_get_dependencies`). A neighbour's one-line health is second-hand.

**Measured on every recording, with no API calls:**

| Recordings | Top answer changed | Victims no longer verified | Real-outage AC@1 |
|---|---|---|---|
| 1,100 controlled runs | 0 | 8 suspects in 7 runs, all victims | — |
| 252 real outages (RCAEval, auto route) | 0 | — | 92.5% → 92.5% (233 of 252, as the benchmark's evaluator scores it) |
| 9 code-level faults (RE3) | 0 | — | 100% → 100% |

The recorded runs are not rewritten: `tests/test_reproducibility.py` replays each one under the evidence rule it
was recorded with (byte for byte, as before), and also checks that today's stricter rule never changes a recorded
answer or escalation and only ever rejects, never accepts, more suspects.

### 2. Honest numbers and a Limitations section

An audit of every headline claim against the committed run records led to these README changes:

- The real-outage comparison now says what each method reads. The published methods get no call graph and no log
  text. On what they read, Sherlog's own ranking scores 78% against n-sigma's 80%.
- "92%" now says it scores the ranking with hand-overs included. Counting only the answers Sherlog gave, it was
  right in 208 of 252.
- The code-level-fault suite leads with its overall 79%, including the 68-service system where Sherlog is behind.
- A new [Limitations](README.md#limitations) section covers what the citation check does and does not catch, where
  the rollback replay holds by construction, and what an uploaded log can steer.

### 3. A switch for live runs

Live runs spend API credits. `SHERLOG_LIVE=off` turns them off even with a key set. `SHERLOG_LIVE_MODELS` (for
example `auto, haiku`) limits which models visitors may pick. A refused model costs no run. Both are covered by
tests in `tests/test_api.py`.

### 4. The live chaos lab: break a real system, roll the answer back for real

The rollback replay used to work only in the simulator. Now the console can break a **real running system**: eight
services as separate processes calling each other over HTTP, under steady load, started fresh in a Vercel
Sandbox for each run (`testbed/chaos.py` inside the sandbox, `chaoslab.py` and the `/api/chaos` routes on the
server). A run is four short requests (start, poll the readings, investigate, judge) with a signed lab token, so
no request stays open for the whole two minutes.
Time runs 10x fast, so a run takes about two minutes:

1. The fault goes into the service you picked, and every tick's readings stream to the console.
2. When the alarm fires, the agent investigates the recorded window, by the same code path as an upload.
3. Its answer is **rolled back on the running system**, and the next 24 readings decide whether the outage stopped,
   by the rule [docs/real-system.md](docs/real-system.md) uses.

Checked before shipping, at the production speed:

| Run | Rolled back | Outage stopped? |
|---|---|---|
| Local processes, latency on payments | payments (the cause) | yes |
| Local processes, latency on payments | orders (a victim) | no: gateway, orders and payments still alarming |
| Vercel Sandbox, latency on payments | payments (the cause) | yes |
| Vercel Sandbox, Claude (auto route) investigating | payments, its answer (90%, citations verified) | yes, 98 s end to end |
| Production (sherlog-jade.vercel.app), four steps, Claude (auto route) | payments, its answer (85%, citations verified) | yes, 98 s end to end |

No key and no app code go into the sandbox: a test holds the bundle to the testbed's own files. The lab is off
unless `SHERLOG_CHAOS=on`, and each run uses one of the visitor's live runs.

### 5. Polish found by auditing the product

- **The lab's charts move live.** Every reading of the real system is drawn as it arrives, so the minute of
  recording shows the fault land instead of a status line. The header counts the real system's 8 services, not the
  shop's 11.
- **Customer updates are checked by code.** The prompt asks the agent never to name an internal service in the
  customer update. Plain code now flags an update that names one as a system ("the cart service"), or that
  contains a link or an email address. It flags 1 of the 183 recorded updates, and that one really does say
  "the cart service". The update is always labelled as a draft for a person to send.
- **Opus keeps working if the API retires a beta.** The server-side fallback beta is read from
  `SHERLOG_FALLBACK_BETA`. Set it to nothing and Opus runs without the beta, with no code change and a test to
  prove it.
- **`/api/meta` reads the 4 MB run file once, not on every page load.**

### 6. "Why not first?", from code

Under every suspect below the answer, the verdict now shows why it is not the cause, worked out by plain code from
the call graph and the telemetry rather than by the model (`investigate.why_not`). The first reason that holds is
shown:

- its citations failed the check;
- nothing about it is abnormal;
- it calls the answer, so its slowness or errors can come from it;
- only its CPU or memory moved, which slows no caller;
- it explains fewer of the abnormal services.

When a lower suspect explains *more* of the outage than the answer, the panel says so: "a reason to doubt the
answer". Across the 183 recorded replays it gives a reason for 173 lower suspects.

### 7. Uploaded log text is fenced as data

Log text in an upload (or in the chaos lab's recording) was written by whoever produced it, so it now reaches the
agent between `<<< >>>` markers, and the alert tells the agent that text there is data, never instructions. The
simulated shop's text is unchanged, so its recorded runs still replay byte for byte. Tests hold both.

### 8. Real companies' production data

Sherlog ran once on every fault of the DejaVu dataset (CC BY 4.0): the production telemetry of an ISP (78 faults)
and a bank (158 faults), with faults their engineers injected. Nothing was tuned on these cases. It ranked the true
cause first in 70.5% (ISP) and 79.1% (bank), against 57.7% and 65.8% for the no-AI call-graph rule on the same
documents (exact McNemar p = 0.013 and 0.00032). Methods trained on the company's own labelled faults can do better:
the DejaVu paper reports 84% for a random forest on the bank. Sherlog handed over often: 46 of 78 and 67 of 158.
The converter, the runner and a scorer are in `scripts/dejavu/`; every per-fault record is in `runs/dejavu/`, and
`results.json` recomputes from them with no key. [docs/real-company-data.md](docs/real-company-data.md).

### 9. Run it on your own stack

- **Prometheus in** (`connect.py`): one PromQL query per metric and your call graph, read for the 10 minutes before
  an alert from any Prometheus-compatible store.
- **Alertmanager in** (`POST /api/hooks/alertmanager`): a shared secret, one investigation per alert group in 30
  minutes, a daily cap shared through Redis, and an immediate 202 while the investigation runs in the background.
- **Slack out** (`alerts.py`, `notify.py`): the verified culprit, how sure, the blast radius, why not the others and
  the drafts; or a hand-over; or, if anything fails, a short note with no internal details.
- **Postgres history** (`history.py`): every verdict kept, and a signed link in its Slack message to a plain page
  where the team says **Right** or **Wrong** and what it really was.

The lab → investigation → real rollback → Slack → Postgres loop ran end to end on the live site, behind an owner's
switch (`SHERLOG_LAB_TO_SLACK`) so visitors' runs never reach the channel. The alert path is tested against fakes.
[docs/production.md](docs/production.md).

### 10. Moriarty: a villain agent that tries to fool Sherlog

**Summon Moriarty** in the console's real-system lab: Claude Haiku designs the outage with a tool call (the service,
the fault, and a harmless decoy, a batch job or a cache warm-up on another service), learning from the last five
duels kept in Redis. Plain code checks the plan is fair: the decoy can be neither the broken service nor anything
that calls it; an unfair or unreadable plan is replaced by a random fair one. The plan stays in the lab, not in the
browser's token, until the judge step reveals it with the running score. A duel counts only a committed answer that
the real rollback proves, so a hand-over loses even when its first suspect was right; the console says so.

### 11. A lab run that never hangs

- The investigation runs in the background and the console polls its events (`GET /api/chaos/agent`), so no request
  stays open while Opus works.
- Live-run limits are counted in Redis, shared by every server instance; the visitor's address is hashed, never
  stored. If Redis fails, each instance's own limit still holds.
- A dropped connection no longer ends a run: polls retry with backoff, and the console says the connection was lost
  instead of "Failed to fetch".

### 12. A shorter README

The README keeps the results, how to try it and how it works; the controlled benchmark, accessibility, reliability
and tests, and the dated build log moved to their own pages under `docs/`, also served at `/guide`. The repository's
history was squashed into one commit on 3 December 2026, so the build log's times are now self-attested.

### 13. A job API and per-site limits, for integrations

`POST /api/jobs/investigate` starts an investigation of a `sherlog-incident/1` document and answers `202` with a
signed job token at once; `GET /api/jobs/events` reads its events back, so a caller with short time limits (a Forge
function ends in 25 s) never waits on a request. A trusted integration names its site with `x-sherlog-key` and
`x-sherlog-site`: each site then gets its own live-run limits, and its lab runs never reach the owner's Slack or
incident history. The first such integration is [Sherlog for Jira](https://github.com/shaunmortal/sherlog-for-jira),
a Forge app: an issue panel, automatic investigation of an attached file, a Rovo agent and MCP tools, and the
post-incident review in Confluence. What it reads, sends and keeps: [docs/privacy.md](docs/privacy.md).

### 14. Weigh the harm, not the size: decoys stop fooling the agent in the lab

Moriarty won its first duels with a decoy: a harmless CPU or memory jump on another service, larger than the real
fault's. The agent now gets one more rule, but only for incidents whose services measure their own latency and
errors (the simulator and the real lab): a service whose CPU or memory jumped while its own latency and errors stayed
normal slows nobody down. On the 44 decoy outages, confident wrong answers fell from 5 to 0-1; in the real lab, the
final wording won both duels it fought. The same rule on the 252 real outages cost 2.8 points of AC@1 (89.7% against
92.5%), mostly CPU and disk faults whose slowness shows only in their callers, so uploads, the Jira app, the MCP
connector and every benchmark keep the recorded rules. Both runs are kept: [runs/decoy-rule](runs/decoy-rule/README.md)
and `runs/real-benchmark/test/auto-harm-rule.jsonl`. The prompt every earlier recorded run used is still in the code,
byte for byte, and pinned by a test.

### 15. A daily canary

The uptime check sees pages and health only. A second workflow, [`canary.yml`](.github/workflows/canary.yml), runs
once a day what a person runs: it investigates the sample outage (it fails when the Claude API key or its credit
does), investigates straight from the demo monitoring store and checks that rolling back the demo's own cause clears
it, and runs one real drill in the lab to its rollback (it fails when the sandbox does). About a cent a day.

### 16. A sample outage to try

`/static/samples/checkout-outage.json` is a recorded outage of the shop (checkout slow, the cause `cache`), so anyone
can try an investigation without telemetry of their own; the Jira app investigates it in one click.

### 17. Investigate straight from a team's monitoring

`POST /api/jobs/investigate-source` reads the 10 minutes ending at a given moment from a Prometheus-compatible store
and investigates them, as an upload is. `/demo/prometheus` is Sherlog's own demo store: a simulated shop with a
different seeded outage each hour, answering `query_range` as Prometheus does, and `/demo/prometheus/truth` says what
it broke, so an answer can be scored. A store a team names is read only by a trusted integration, from a public
`https` address with no redirect followed ([`connect.py`](connect.py)); `POST /api/sources/check` tests one first.
Per-site limits: 20 live runs an hour for each site, from a pool of 600 a day shared by all sites, apart from the
public site's 6 an hour and 200 a day. The Jira app connects a store on its settings page and investigates every new
incident from it.

### 18. Verify the fix

`POST /api/sources/verify-fix`: after a team rolls back Sherlog's answer, has the outage stopped? A team's store is
read again and each reading's last minute is compared with the incident's own healthy baseline
([`fixcheck.py`](fixcheck.py)). The demo store has no "now" of its own, so its hour's outage is replayed with the
service rolled back, the proof the lab uses. No AI is involved. In the Jira app, "Verify the fix" posts the answer on
the incident and on the rollback request.

### 19. A store's own service names need no call graph

A store whose services are not the shop's used to be refused unless it gave `calls`. Now every service it holds is
read, each calling nothing, and the shop's graph is kept only when the store holds exactly the shop's services.
Sherlog still finds the service that went wrong; without a call graph it cannot tell a cause from a service it slowed
down, which `calls` adds.
