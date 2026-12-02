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
