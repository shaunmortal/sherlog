"""Sherlog's reports out, and the small shared state that keeps them safe: a Slack incoming webhook
(SHERLOG_SLACK_WEBHOOK_URL) for the verified verdict, and Upstash Redis over its REST API (KV_REST_API_URL,
KV_REST_API_TOKEN, set by the Vercel Marketplace integration) for "only once" guards shared by every server
instance. Standard library only; every value comes from the environment and none is ever logged or returned."""
from __future__ import annotations

import json
import os
import urllib.request
from collections.abc import Callable, Mapping

SLACK_HOST = "https://hooks.slack.com/"
TIMEOUT_SECONDS = 10

Send = Callable[[urllib.request.Request], bytes]  # performs one HTTP request, returns the body (injectable in tests)


def _send(request: urllib.request.Request) -> bytes:
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as res:
        return res.read(100_000)


def slack_configured(env: Mapping[str, str] = os.environ) -> bool:
    return env.get("SHERLOG_SLACK_WEBHOOK_URL", "").startswith(SLACK_HOST)


def post_slack(message: dict, env: Mapping[str, str] = os.environ, send: Send = _send) -> None:
    """Post one message to the team's channel; ValueError if no Slack webhook is configured."""
    url = env.get("SHERLOG_SLACK_WEBHOOK_URL", "")
    if not url.startswith(SLACK_HOST):
        raise ValueError("no Slack webhook is configured (SHERLOG_SLACK_WEBHOOK_URL)")
    send(urllib.request.Request(url, data=json.dumps(message).encode(), method="POST",
                                headers={"Content-Type": "application/json"}))


def redis_configured(env: Mapping[str, str] = os.environ) -> bool:
    return bool(env.get("KV_REST_API_URL") and env.get("KV_REST_API_TOKEN"))


def redis(command: list, env: Mapping[str, str] = os.environ, send: Send = _send):
    """One Redis command over Upstash's REST API, e.g. ["SET", "k", "v", "NX", "EX", 60]; returns its result."""
    request = urllib.request.Request(env["KV_REST_API_URL"].rstrip("/"), data=json.dumps(command).encode(),
                                     method="POST", headers={"Authorization": f"Bearer {env['KV_REST_API_TOKEN']}",
                                                             "Content-Type": "application/json"})
    answer = json.loads(send(request))
    if "error" in answer:
        raise RuntimeError(f"redis: {answer['error']}")
    return answer.get("result")


def once(key: str, seconds: int, env: Mapping[str, str] = os.environ, send: Send = _send) -> bool:
    """True the first time `key` is claimed in `seconds`, across every server instance; False after that."""
    return redis(["SET", f"sherlog:{key}", "1", "NX", "EX", int(seconds)], env, send) == "OK"
