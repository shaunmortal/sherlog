# Run it on your own stack

Sherlog can watch a real system: an alert from Alertmanager starts an investigation on the 10 minutes of your own
Prometheus metrics before it, the verified verdict goes to your Slack channel, and every verdict is kept in your
Postgres with a link where the team says whether it was right. Everything is configured by environment variables, so
no address or secret lives in the repository.

```text
Alertmanager ──webhook──▶ /api/hooks/alertmanager ──▶ your Prometheus: 10 minutes before the alert
                                                         │
                     Slack ◀── verdict + "Was this right?" ◀── the same agent, verifier and 80% rule as the console
                                                         │
                     Postgres: every verdict, and the team's feedback on it
```

## What it needs

| Variable | What it is | Needed for |
|---|---|---|
| `ANTHROPIC_API_KEY` | Your Anthropic key | every investigation |
| `SHERLOG_PROM_URL` | The base URL of a Prometheus-compatible store (Prometheus, Mimir, Thanos, VictoriaMetrics, Grafana Cloud) | alerts |
| `SHERLOG_PROM_TOKEN` | Optional bearer token for the store | alerts |
| `SHERLOG_PROM_CONFIG` | JSON: one PromQL query per metric, the service label, and optionally your call graph (below) | alerts |
| `SHERLOG_HOOK_SECRET` | A long random string; Alertmanager sends it as a bearer token | alerts |
| `SHERLOG_SLACK_WEBHOOK_URL` | A Slack incoming webhook (only `https://hooks.slack.com/` is accepted) | alerts |
| `KV_REST_API_URL`, `KV_REST_API_TOKEN` | Upstash Redis (the Vercel Marketplace sets them) | alerts: one investigation per alert group in 30 minutes, and a daily cap shared by every instance |
| `SHERLOG_ALERT_RUNS_PER_DAY` | Optional daily cap on alert investigations, 50 by default | alerts |
| `DATABASE_URL` | Postgres, for example Neon from the Vercel Marketplace | the incident history and feedback |

Without `SHERLOG_PROM_URL` or `SHERLOG_HOOK_SECRET` the alert hook answers 503 and does nothing; without Redis or Slack it
refuses too, so a half-configured server never investigates.

## 1. Point it at your metrics

`SHERLOG_PROM_CONFIG` names a PromQL query for each of Sherlog's four metrics. Each must return one series per service,
labelled with `service_label`:

```json
{
  "service_label": "service",
  "queries": {
    "latency_ms": "1000 * histogram_quantile(0.95, sum by (service, le) (rate(http_request_duration_seconds_bucket[1m])))",
    "error_rate": "sum by (service) (rate(http_requests_total{code=~\"5..\"}[1m])) / sum by (service) (rate(http_requests_total[1m]))",
    "cpu_pct": "100 * sum by (service) (rate(process_cpu_seconds_total[1m]))",
    "memory_mb": "sum by (service) (process_resident_memory_bytes) / 1e6"
  },
  "calls": {"gateway": ["auth", "orders"], "orders": ["payments", "inventory"], "auth": [], "payments": [], "inventory": []}
}
```

`calls` is your call graph (who calls whom). Leave it out and each of your services is mapped onto the demo shop's by
the job it does, which is much weaker: give the graph if you can. `rename` maps a label value to the name Sherlog
should use. The queries run over `query_range` at a 5-second step for the 10 minutes before the alert; an answer over
5 MB is refused.

A service may lack some of the four (a database has no HTTP latency): it is investigated on the ones it has, and one
with none is left out, its callers then calling what it called. CPU and memory are read as `cpu` and `memory`, with no
cap at 100% (the query sums cores and instances) and a noise floor of 1% of each service's own level, not the
simulator's fixed one.

## 2. Send it your alerts

In Alertmanager, add a receiver and route the alerts you want investigated to it:

```yaml
receivers:
  - name: sherlog
    webhook_configs:
      - url: https://YOUR-DEPLOYMENT/api/hooks/alertmanager
        send_resolved: false
        http_config:
          authorization:
            credentials: YOUR_SHERLOG_HOOK_SECRET
```

The hook answers at once (202) and investigates in the background: only firing alerts count, the same alert group is
investigated once in 30 minutes, and past the daily cap it says so instead. Its own no-AI alarm runs first on your
telemetry; if nothing looks abnormal, Slack is told that instead of guessing.

## 3. Read the verdict in Slack

The message names the root cause and how sure Sherlog is, says its citations were checked by code, gives the blast
radius ("it explains these abnormal services"), why each other suspect is not first, and drafts of the ticket note and
the customer update, with anything plain code flagged in the update. When Sherlog is not sure, the message says it
was handed to a person and names the first suspect. If anything fails on the way, the channel still gets a short note
with no internal details.

## 4. Tell it whether it was right

With `DATABASE_URL` set, every verdict is saved (the table `sherlog_incidents` is created on first use) and its Slack
message ends with **Was this right? Tell Sherlog**: a signed link to a plain page with the verdict and two buttons,
**Right**, or **Wrong** and what it really was. The link's signature is the only key, so only people who can see the
message can answer it. `history.accuracy` reads how often the team judged Sherlog right on its own outages.

## The chaos lab and Moriarty

The console's real-system lab starts eight real services in a Vercel Sandbox, breaks one, lets the agent investigate
and rolls its answer back for real. It is off unless `SHERLOG_CHAOS=on`, since each run uses about two minutes of
sandbox time; `SHERLOG_CHAOS_LAB=local` runs the same processes on the server's own machine for development.
**Summon Moriarty** lets a villain agent (Claude Haiku) choose the service, the fault and a harmless decoy, learning
from the last duels kept in Redis; code checks the plan is fair before it runs. `SHERLOG_LAB_TO_SLACK=on` also sends
each finished lab run to your Slack and history, with what the real rollback did: useful for a demo, off by default
so visitors' runs never reach your channel.

## What has been tested, and what has not

- **Tested end to end on the live deployment:** the lab run → investigation → real rollback → Slack message →
  Postgres history loop, and the Slack test message.
- **Tested with fakes only:** the Alertmanager hook, the Prometheus queries and the feedback page run in the test
  suite against a fake store, a fake Redis and SQLite. No real Prometheus has sent Sherlog an alert yet.
- **Not built yet:** Sherlog never rolls anything back in your production system (it only suggests), and there are no
  user accounts: anyone with the Slack link can give feedback.
