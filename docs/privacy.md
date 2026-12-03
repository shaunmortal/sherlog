# Privacy and data handling

What Sherlog reads, sends, keeps and writes: on its own site, and in Jira and Confluence through the Sherlog for Jira
app. Sherlog never changes anything in your systems: its tools are read-only, and its drills break only its own demo
services in a temporary sandbox.

## Sherlog for Jira

| | What |
|---|---|
| **Reads** | The issue it runs on (its key and summary), the JSON files attached to it, and the Confluence spaces you can see, so you can pick one for a review |
| **Sends to Sherlog** | For a drill: the service and the fault you pick, or nothing when Moriarty chooses. For an attached file: the telemetry in a `sherlog-incident/1` file, and only such files. With both: your site's cloud id, so each site gets its own usage limits. No issue text, comments, people or email addresses |
| **Keeps** | In your site's Forge app storage, hosted by Atlassian: one summary per issue of Sherlog's last run (the verdict, its proof, the drafts, and the evidence trail: each read-only call the agent made, with the first line of what it saw), the team's yes or no on the verdict, the links to its review page and to any rollback request filed, and whether the fix was verified; and a shorter summary of each of the issue's 5 runs before it (no drafts, no trail) |
| **With your monitoring connected** | A Jira admin saves the store's URL and queries in your site's Forge app storage, and its token, if any, as a Forge secret; they are sent to Sherlog only when it reads the store for an investigation, and Sherlog keeps neither. Sherlog reads the 10 minutes around the incident (the 10 before now, or from 5 minutes before the start a responder picks), and for a fix check those 10 again and the last 10, and nothing else |
| **Writes** | An internal comment on the issue, never shown to service-desk customers; and, only when you ask, a post-incident review page in the Confluence space you pick, linked from the issue |

## Sherlog's server (sherlog-jade.vercel.app)

- **Investigations.** Telemetry sent for an investigation goes to Anthropic's Claude API, which runs the investigation,
  under Anthropic's commercial terms for API customers.
- **Short-lived state.** An investigation's events are kept in Redis (Upstash) for at most 15 minutes, so the app can
  read them, and then expire. Live-run limits count runs per site, or per visitor under a hashed address that is never
  stored as it is; those counters expire within two days.
- **Monitoring stores.** A store named by the Jira app is read only from a public `https` address (no private,
  loopback or cloud-internal address), with no redirect followed, and only for a request carrying the app's partner
  key. Its token is used for those queries and never stored; the telemetry read is investigated like an upload. Checking
  a fix reads the same store twice more (the incident's 10 minutes and the last 10) and keeps nothing.
- **Drills.** Each drill runs Sherlog's own eight demo services in a fresh Vercel Sandbox, which stops itself within
  about five minutes and holds nothing of yours.
- **Logs.** The hosting platform logs request paths and errors, not request bodies.
- **The owner's own alerts.** Sherlog's Slack reports and incident history are for the server owner's own alerts. Runs
  from the Jira app are never sent to them.

## Self-hosting

Sherlog is open source under the MIT License: a team can run its own server with its own keys, so telemetry never
leaves its accounts. See [Run it on your own stack](production.md).

## Contact

Questions and requests: open an issue at <https://github.com/shaunmortal/sherlog/issues>.
