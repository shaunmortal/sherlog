# Accessibility, reliability and tests

## Accessibility

The story page, the console and the status page were built to WCAG 2.2 AA.

**What was done**

- **Keyboard.** Every control works from the keyboard. Every page has a skip link. During a replay, **Skip to verdict** plays the rest of the recording without its pauses and moves focus to the verdict. The service, fault, model and difficulty pickers are radio groups, and the console's views are tabs, both moved with the arrow keys. Guessing works from the keyboard on the story page's cards and the console's map and telemetry rows.
- **Screen readers.** Each tool call, the verdict, the rollback result, the auto handoff, the scoreboard and the triage result are announced through a polite live region. The alarm chart, the confidence bars and the 3D shop have text alternatives, and each telemetry row reads out its metric, value and health.
- **Seeing.** Text contrast meets AA in both the light and the dark theme. The theme button says which theme it switches to. Pointer targets meet the WCAG 2.2 minimum target size.
- **Motion.** The pages follow the reduced-motion setting: a fresh verdict is brought into view without a scroll animation, and its ring appears and goes without a fade. The story page has a **Pause motion** button for the 3D shop, its captions, the marquee and the looping hints, and the console's telemetry has a **Pause** button.

**How it was measured**

- **axe-core 4.10.2**, with the WCAG 2.0, 2.1 and 2.2 A and AA rules plus best practices: **0 violations** on `/`, `/console` and `/status`, on `/guide`, `/guide/mcp` and `/guide/real-benchmark`, on `/reference` and the 404 page, and on `/docs` (Swagger UI in our own page, also after Try it out), in light and dark, at 1440×900 and 390×844. The story page was also checked scrolled through, at the bottom and after a guess. The console was checked idle, on the replay list, while a replay plays, after a replay's verdict, on the Evidence view, and after triaging the shop sample and the custom-graph sample in Your data.
- **Lighthouse accessibility: 100** on the story page, the console and the status page, with its mobile and desktop settings.

**Not covered:** forced-colors (high contrast) mode was not tested, and no one who relies on a screen reader or other assistive technology has tested the pages. Automated checks find only some kinds of barrier.

## Reliability

- **Status.** [`/status`](https://sherlog-jade.vercel.app/status) shows whether live investigations are on, how many recorded outages can be replayed, today's live runs against the daily limit, and the deployed version. [`GET /api/health`](https://sherlog-jade.vercel.app/api/health) returns the same as JSON. It makes no API calls and shows no secrets.
- **Recorded outages always work.** All 183 recorded investigations replay with no API key, so the demo still works when live mode is off or the day's live runs are used up: the Opus agent's 176 (132 normal, 44 hard) and the 7 wrong hard-mode answers the rollback caught.
- **Uptime.** Every page but `/docs`, and `/api/health`, answer `HEAD` as well as `GET`, because uptime monitors send `HEAD`. A workflow, [`uptime.yml`](../.github/workflows/uptime.yml), checks the live pages, the health endpoint both ways, MCP and the security headers on a schedule, and [`/status`](https://sherlog-jade.vercel.app/status) shows the live state at any time. Once a day a second workflow, [`canary.yml`](../.github/workflows/canary.yml), runs what a person runs: it investigates the sample outage and runs one real drill to its rollback, so a failed Claude key, spent credit or a broken sandbox alerts the repo before anyone meets it.
- **API reference.** [`/reference`](https://sherlog-jade.vercel.app/reference) lists every route with its parameters and request body, built from the server's OpenAPI schema in the site's own accessible style; [`/openapi.json`](https://sherlog-jade.vercel.app/openapi.json) is the schema, and Swagger UI at [`/docs`](https://sherlog-jade.vercel.app/docs) lets developers try each route.
- **Security headers.** Every response carries a content security policy with no `'unsafe-inline'` and no `'unsafe-eval'` (each page's own inline code is allowed by its SHA-256 hash), `X-Content-Type-Options: nosniff`, `Referrer-Policy`, `X-Frame-Options: DENY`, a `Permissions-Policy` and `Cross-Origin-Opener-Policy`. A browser check loads eight pages, from the story page to the docs, with the policy enforced and expects no violation.
- **Pinned CDN files.** Every CDN file is pinned to an exact version with Subresource Integrity, and the content security policy allows only those two package folders on the CDN.
- **For crawlers and security researchers.** [`/robots.txt`](https://sherlog-jade.vercel.app/robots.txt), [`/sitemap.xml`](https://sherlog-jade.vercel.app/sitemap.xml) and [`/.well-known/security.txt`](https://sherlog-jade.vercel.app/.well-known/security.txt).
- **Dead links.** An unknown address shows a 404 page in the site's style, in both themes; API clients still get JSON.
- **No layout shift.** The console keeps every box in place while its data loads; a browser check measures under 0.1 on `/`, `/console` and `/status`, on a phone and a laptop.
- **Pinned dependencies.** [`requirements.txt`](../requirements.txt) pins the exact versions the tests pass with.
- **Link previews.** All three pages carry a share preview image, [`static/og.jpg`](../static/og.jpg).
- **Clear errors, never a hang.** Every live failure ends the stream with a reason the console shows: a missing or invalid key, a model the key cannot use, the API's rate limit, a timeout, no connection, an API error. The verdict then goes to a human. Each model call gives up after 120 s, with 1 retry.
- **Limits.** Live runs are limited to 6 an hour per visitor and 200 a day, counted in Redis across every server instance when it is configured (the visitor's address hashed, never stored), else per instance. Over the limit you get a 429, and with live mode off a 503, each saying what to try instead. A bad upload gets a 422 that names the field; a body over 2 MB gets a 413.

## Tests

1,921 pytest tests run in CI on every push and pull request, with no API key:

| File | Tests | What it covers |
|---|---:|---|
| [`tests/test_reproducibility.py`](../tests/test_reproducibility.py) | 1,285 | Every recorded run re-simulated from its seed, its tool results compared exactly, its verdict re-checked by today's verifier, and every replay's checks pinned ([how](reproducibility.md)) |
| [`test_core.py`](../test_core.py) | 121 | The simulator, the agent loop against a scripted fake model, the verifier, the blast radius, the rollback, the auto route and the call-graph rule |
| [`tests/test_site.py`](../tests/test_site.py) | 87 | The security headers and the policy's hashes, robots.txt, the sitemap, security.txt, the 404 page, the API reference, and the console's first paint |
| [`tests/test_mcp_investigate.py`](../tests/test_mcp_investigate.py) | 66 | The MCP investigation: every look-up tool word for word what Sherlog's own agent sees, `check_answer`, and that no tool but the reveals leaks the culprit |
| [`tests/test_mcp.py`](../tests/test_mcp.py) | 65 | The MCP connector's lifecycle, tools and errors, `llms.txt`, and that the README and `llms.txt` quote the real outages as `results.json` has them |
| [`tests/test_guide.py`](../tests/test_guide.py) | 54 | The docs pages' renderer, their routes, and that every internal link and anchor resolves |
| [`tests/test_api.py`](../tests/test_api.py) | 45 | Every route and every failure path of a live run, and the live-run limits shared through Redis |
| [`tests/test_sources.py`](../tests/test_sources.py), [`tests/test_fixcheck.py`](../tests/test_fixcheck.py) | 23 | Monitoring stores: the demo store, the checks on a named store (https only, public addresses, no redirects, the partner key), a store's own service names with no call graph, and checking a fix after a rollback |
| [`tests/test_topology.py`](../tests/test_topology.py) | 30 | Uploads with their own call graph, from the checks on `calls` to the agent, the routes and the converter |
| [`tests/test_byo.py`](../tests/test_byo.py) | 26 | The upload format, triage and the converter |
| [`tests/test_testbed.py`](../tests/test_testbed.py) | 22 | The real multi-process testbed's fault schedule, telemetry conversion, rollback decision and teardown |
| [`tests/test_metrics.py`](../tests/test_metrics.py) | 20 | Uploads that bring their own metric names |
| [`tests/test_chaoslab.py`](../tests/test_chaoslab.py) | 23 | The chaos lab and Moriarty's duels on a scripted sandbox: signed lab tokens, the four steps, the hidden plan, polling, the Slack switch, and the harm rule given to the lab's incidents only |
| [`tests/test_openmodel.py`](../tests/test_openmodel.py) | 16 | The adapter that runs the same agent loop on open-weights models |
| [`tests/test_benchmark_adapter.py`](../tests/test_benchmark_adapter.py) | 9 | The converter of the public benchmark's cases |
| [`tests/test_alerts.py`](../tests/test_alerts.py) | 7 | Alertmanager payloads, outage keys and the Slack message |
| [`tests/test_connect.py`](../tests/test_connect.py), [`tests/test_notify.py`](../tests/test_notify.py), [`tests/test_history.py`](../tests/test_history.py) | 15 | The Prometheus connector, Slack and Redis, and the incident history and feedback page (on SQLite) |
| [`tests/test_moriarty.py`](../tests/test_moriarty.py), [`tests/test_dejavu_score.py`](../tests/test_dejavu_score.py), [`tests/test_canary.py`](../tests/test_canary.py) | 7 | Moriarty's fairness rule and fallback, the DejaVu scores recomputed from the committed records, and the daily canary's polling |

[`tests/test_e2e.py`](../tests/test_e2e.py) adds 73 browser checks that run in CI against the app started on the runner with no API key: the content security policy on eight pages with no violation, layout shift under 0.1, axe-core on nine pages in both themes at laptop and phone size, and the main flows of the story page and the console, from a guess to a replay's verdict and **Skip to verdict**.
