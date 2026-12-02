# How it was built

A dated log of the first two days, written from the local file timestamps and the original git history, all in IST (UTC+5:30). That history was squashed into one commit on 3 December 2026, so these times can no longer be checked against the public repository. What was added from 1 December is in the [changelog](../CHANGELOG.md).

| When (IST) | What it added |
|---|---|
| Nov 14, 04:21 | The project starts: `.env.example` and the Python environment are created, the first test run follows at 04:24 and the license at 04:35. |
| Nov 14, 09:03–09:16 | The normal benchmark is recorded: the Opus agent, one-prompt Opus, the Haiku and Sonnet agents and the agent without logs (`runs/bench*.jsonl`). |
| Nov 14, 09:21–09:24 | The hard-mode benchmark is recorded: the Opus, Haiku and Sonnet agents and one-prompt Opus (`runs/bench-hard-*.jsonl`). |
| Nov 14, 17:42 | First commit, pushed within a minute: the simulator, the agent, the verifier, the benchmark with its nine recorded run files, the console, the story page and the core tests. The deploy was linked at 17:43, and the README's images are dated 17:53 to 18:02. |
| Nov 14, 17:46–18:03 | The live demo links and a README rebuilt around the results. |
| Nov 15, 00:43–00:54 | The story page's scroll ribbon. |
| Nov 15, 01:41–02:04 | Bring your own outage and its converter; the status page, `/api/health` and explicit live-run failures; route and failure-path tests and CI; the rollback replay; WCAG 2.2 AA on the console and the story page. |
| Nov 15, 02:21–02:45 | The rollback-as-gate what-if; the rollback shown on the story page and in the console; the Your data tab. |
| Nov 15, 03:16–04:58 | The docs lead with what is new; fixes to triage, upload errors, keyboard focus and touch targets; corrected test counts and claims; CI actions upgraded. |
| Nov 15, 05:54–06:19 | The no-AI call-graph rule; replays of the wrong answers the rollback caught; `HEAD` answers, the `/docs` reference, pinned dependencies, the link preview image and the uptime check; the console's first screen leads with replay #41 and hard mode, the story page's hero links to replay #41, and both label each check precisely. |
| Nov 15, 07:10–08:46 | Review fixes: focus after the replay and jump buttons, precise check wording, the story page's headline set against the call-graph rule, the one outage where the rollback missed the true cause; the demo video's results now show both no-AI rules. |
| Nov 15, 08:56–10:35 | Uploads with their own call graph; tests that re-run every recorded run from its seed; the README's banner, numbers and clips; the MCP connector and `llms.txt`. |
| Nov 15, 10:47–12:31 | The public benchmark of real outages: the converter, the dev/test split frozen at 11:09 before any live call, the dev and test runs, the published baselines re-run with the benchmark's own runner, and the checks of n-sigma's window and of a learned prior. |
| Nov 15, 13:01–13:42 | Two open-weights models behind the same gate; the real-outage result leads the README, the story page and the console's evidence; **Skip to verdict**, and a verdict that comes into view when it lands. |
| Nov 15, 13:49–14:17 | Security headers and a content security policy, crawler files, a 404 page and the API reference; a console whose layout holds still while it loads; browser checks in CI (security policy, layout shift, axe-core); Sherlog on 30 real outages of a real multi-process system, with real rollbacks. |
| Nov 15, 14:40–15:43 | The 2:48 demo video; Sherlog as an MCP investigator, where your own model investigates and Sherlog's code checks the answer, with a real model investigating outage 41 through the live server; the console's stats lead with the real outages; the uptime check covers the pages, MCP and the headers. |
| Nov 15, 15:53–16:48 | The docs on the site at `/guide`; an accessible Swagger page; CDN files pinned with integrity hashes and a narrower policy; a second real-outage suite of code-level faults, its dev/test split frozen at 15:53 before any live call. |
| Nov 15, 21:15 | The last 10 code-level cases run under a second spend cap, so that suite covers all 81 held-out cases. |
