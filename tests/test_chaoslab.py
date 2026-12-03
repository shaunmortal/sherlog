"""The live chaos lab (chaoslab.py, testbed/chaos.py and the /api/chaos routes) on a scripted backend: no sandbox,
no key."""
import io
import json
import tarfile

import pytest
from fastapi.testclient import TestClient

import app
import chaoslab
import investigate
import sim
from testbed import chaos
from testbed.system import SERVICES

CAUSE, VICTIMS = "payments", ("orders", "gateway")  # orders calls payments, gateway calls orders
HOT = (CAUSE, *VICTIMS)
ONSET = 90
SECRET = b"test-secret"


def _sample(k: int, hot: tuple[str, ...] = ()) -> dict:
    """One reading per service: steady with a little noise, or slow for the services in `hot`."""
    return {s: {"latency_ms": 400.0 if s in hot else 20.0 + k % 3, "error_rate": 0.0,
                "memory_mb": 30.0 + k % 2, "cpu_pct": 5.0 + k % 4} for s in SERVICES}


def _line(event: dict) -> str:
    return json.dumps(event)


class ScriptedBackend:
    """What testbed/chaos.py writes for a latency fault on payments: the window at once, then, after a rollback,
    the readings that follow it; rolling back the cause cools everything, anything else changes nothing."""

    def __init__(self, recorded: bool = True):
        self.lines, self.files, self.claims, self.sent, self.destroyed = [], {}, set(), [], set()
        self.recorded = recorded

    def start(self, service, fault, decoy=None):
        self.started = (service, fault, decoy)
        self.lines = [_line({"type": "up"})] + [
            _line({"type": "tick", "k": k, "sample": _sample(k, HOT if k >= ONSET else ())})
            for k in range(sim.WINDOW_TICKS if self.recorded else 10)]
        if self.recorded:
            self.lines.append(_line({"type": "window", "start": 1000.0, "tick_seconds": 0.5, "logs": []}))
        return "lab1"

    def read(self, lab, start):
        return self.lines[start:]

    def send(self, lab, instruction):
        self.sent.append(instruction)
        service = instruction.get("rollback")
        if service not in SERVICES:
            self.lines.append(_line({"type": "refused", "service": service, "known": list(SERVICES)}))
            return
        self.lines += [_line({"type": "after", "service": service, "k": k,
                              "sample": _sample(k, () if service == CAUSE else HOT)}) for k in range(24)]
        self.lines.append(_line({"type": "after_done", "service": service}))

    def put(self, lab, name, text):
        self.files[name] = text

    def get(self, lab, name):
        return self.files.get(name)

    def claim(self, lab, name):
        if name in self.claims:
            return False
        self.claims.add(name)
        return True

    def destroy(self, lab):
        self.destroyed.add(lab)


def _answering(service: str):
    def investigator(inc):
        yield investigate.telemetry_event(inc)
        yield {"type": "verdict", "answer": service, "causes": [{"service": service}], "escalation": None}
    return investigator


def test_a_sped_up_labs_memory_leak_keeps_pace_with_its_clock():
    from testbed import service
    assert chaos.REAL_TICK_SECONDS == sim.TICK_SECONDS
    speed = chaos.REAL_TICK_SECONDS / chaoslab.TICK_SECONDS  # 10x in the lab
    assert abs(service.leak_step_bytes(speed) - 10 * service.leak_step_bytes()) <= 10  # whole bytes
    # inside the lab's 30 ticks after the fault, the leak now grows to the cap's scale, not a few MB
    grown_mb = service.leak_step_bytes(speed) / service.MB * (30 * chaoslab.TICK_SECONDS / service.LEAK_STEP_S)
    assert grown_mb >= 150


def test_the_sandbox_script_knows_the_simulators_faults():
    assert chaos.FAULTS == tuple(sim.FAULTS)


def test_the_sandbox_gets_only_the_testbed_never_the_app_or_a_key():
    with tarfile.open(fileobj=io.BytesIO(chaoslab.sandbox_bundle()), mode="r:gz") as tar:
        assert sorted(tar.getnames()) == sorted(chaoslab.SANDBOX_FILES)
        sources = [tar.extractfile(name).read().decode() for name in tar.getnames()]
    assert not any(bad in text for text in sources for bad in ("import anthropic", "import app", "import investigate"))


def test_a_lab_token_holds_only_while_signed_and_fresh():
    token = chaoslab.sign({"lab": "lab1"}, SECRET, now=1000.0)
    assert chaoslab.verify(token, SECRET, now=1001.0)["lab"] == "lab1"
    assert chaoslab.verify(token, b"another secret", now=1001.0) is None
    assert chaoslab.verify(token, SECRET, now=1000.0 + chaoslab.TOKEN_SECONDS + 1) is None
    body, sig = token.split(".")
    assert chaoslab.verify(body[:-2] + "x" + body[-1] + "." + sig, SECRET, now=1001.0) is None
    assert chaoslab.verify("garbage", SECRET) is None and chaoslab.verify("", SECRET) is None


def test_polling_maps_the_lines_and_skips_a_half_written_one():
    backend = ScriptedBackend()
    backend.start(CAUSE, "latency")
    backend.lines.append('{"type": "during", "sam')  # still being written
    first = chaoslab.poll(backend, "lab1", 0)
    kinds = [e["type"] for e in first["events"]]
    assert kinds[0] == "lab" and kinds.count("lab_tick") == sim.WINDOW_TICKS
    assert first["events"][-1] == {"type": "lab", "phase": "window"} and first["next"] == sim.WINDOW_TICKS + 2
    assert chaoslab.poll(backend, "lab1", first["next"])["next"] == first["next"]  # the half line waits


def test_rolling_back_the_cause_on_the_real_system_proves_it():
    backend = ScriptedBackend()
    backend.start(CAUSE, "latency")
    events = list(chaoslab.investigate(backend, "lab1", _answering(CAUSE)))
    assert events[0]["type"] == "lab" and events[0]["phase"] == "recorded" and events[0]["alarm"] is not None
    assert events[-1] == {"type": "lab", "phase": "rolling_back", "service": CAUSE} and backend.sent == [{"rollback": CAUSE}]
    rollback, truth = chaoslab.judge(backend, "lab1", CAUSE, "latency")
    assert rollback["type"] == "real_rollback" and rollback["proves"] and not rollback["alarm_after"]
    assert truth["ai_top1"] and truth["rolled_back"] == CAUSE and truth["baseline"][0] in HOT
    assert backend.destroyed == {"lab1"}


def test_rolling_back_a_victim_leaves_the_outage_running():
    backend = ScriptedBackend()
    backend.start(CAUSE, "latency")
    list(chaoslab.investigate(backend, "lab1", _answering("orders")))
    rollback, truth = chaoslab.judge(backend, "lab1", CAUSE, "latency")
    assert rollback["service"] == "orders" and not rollback["proves"]
    assert "payments.latency_ms" in rollback["still_alarming"] and not truth["ai_top1"]


def test_a_run_is_investigated_once_and_judged_only_after_its_rollback():
    backend = ScriptedBackend()
    backend.start(CAUSE, "latency")
    assert chaoslab.judge(backend, "lab1", CAUSE, "latency")[0]["type"] == "error"  # nothing rolled back yet
    list(chaoslab.investigate(backend, "lab1", _answering(CAUSE)))
    again = list(chaoslab.investigate(backend, "lab1", _answering(CAUSE)))
    assert again == [{"type": "error", "message": "This run was already investigated."}]
    assert backend.sent == [{"rollback": CAUSE}]  # no second agent run, no second rollback


def test_investigating_before_the_window_is_recorded_waits_without_using_the_run():
    backend = ScriptedBackend(recorded=False)
    backend.start(CAUSE, "latency")
    events = list(chaoslab.investigate(backend, "lab1", _answering(CAUSE)))
    assert events[0]["type"] == "error" and "still recording" in events[0]["message"] and not backend.claims


def test_an_agent_that_crashes_still_ends_the_run_with_a_reason():
    def crashing(inc):
        yield investigate.telemetry_event(inc)
        raise RuntimeError("boom")

    backend = ScriptedBackend()
    backend.start(CAUSE, "latency")
    events = list(chaoslab.investigate(backend, "lab1", crashing))
    assert {"type": "error", "message": "RuntimeError: boom"} in events
    assert events[-1] == {"type": "lab", "phase": "no_suspect"} and backend.sent == []


# --- the /api/chaos routes ----------------------------------------------------------------------------------

@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setenv("SHERLOG_CHAOS", "on")
    monkeypatch.setattr(app, "_runs_by_ip", {})
    monkeypatch.setattr(app, "_runs_today", {"day": "", "count": 0})
    return TestClient(app.app)


@pytest.fixture
def backend(monkeypatch):
    scripted = ScriptedBackend()
    monkeypatch.setattr(app, "_lab_backend", lambda: scripted)
    monkeypatch.setattr(investigate, "incident_events", lambda inc, **_: _answering(CAUSE)(inc))
    return scripted


def _stream(res) -> list[dict]:
    assert res.status_code == 200 and res.headers["content-type"].startswith("text/event-stream")
    return [json.loads(chunk.removeprefix("data: ")) for chunk in res.text.split("\n\n")[:-1]]


def test_the_lab_is_off_unless_switched_on(api, monkeypatch):
    monkeypatch.delenv("SHERLOG_CHAOS", raising=False)
    res = api.post("/api/chaos", json={"service": CAUSE, "fault": "latency"})
    assert res.status_code == 503 and "recorded outage" in res.json()["detail"]
    assert app._runs_today["count"] == 0


def test_the_lab_refuses_a_service_the_real_system_lacks(api):
    res = api.post("/api/chaos", json={"service": "frontend", "fault": "latency"})
    assert res.status_code == 422 and app._runs_today["count"] == 0


def test_a_whole_run_through_the_routes(api, backend):
    lab = api.post("/api/chaos", json={"service": CAUSE, "fault": "latency", "model": "auto"}).json()["lab"]
    assert app._runs_today["count"] == 1 and CAUSE not in lab.split(".")[1]  # signed, and the lab holds the rest
    polled = api.get("/api/chaos/events", params={"lab": lab, "start": 0}).json()
    assert polled["events"][-1] == {"type": "lab", "phase": "window"}
    events = _stream(api.post("/api/chaos/investigate", json={"lab": lab}))
    verdict = next(e for e in events if e["type"] == "verdict")
    assert verdict["blast"]["abnormal"] and "rollback" not in verdict  # the real rollback replaces the simulated one
    assert events[-1] == {"type": "lab", "phase": "rolling_back", "service": CAUSE}
    after = api.get("/api/chaos/events", params={"lab": lab, "start": polled["next"]}).json()["events"]
    assert [e["type"] for e in after].count("lab_after") == 24 and after[-1]["phase"] == "after_done"
    judged = api.post("/api/chaos/judge", json={"lab": lab}).json()["events"]
    assert judged[0]["proves"] and judged[1]["real_system"] and backend.destroyed == {"lab1"}
    assert app._runs_today["count"] == 1  # the four steps are one live run


def test_a_token_this_server_did_not_sign_finds_nothing(api, backend):
    forged = chaoslab.sign({"lab": "lab1", "service": CAUSE, "fault": "latency", "model": "opus"}, b"guessed")
    assert api.get("/api/chaos/events", params={"lab": forged}).status_code == 404
    assert api.post("/api/chaos/investigate", json={"lab": forged}).status_code == 404
    assert api.post("/api/chaos/judge", json={"lab": "nonsense"}).status_code == 404


def test_a_lab_that_cannot_start_says_so_without_internals(api, monkeypatch):
    class Broken:
        def start(self, service, fault):
            raise RuntimeError("no sandbox for you")

    monkeypatch.setattr(app, "_lab_backend", lambda: Broken())
    res = api.post("/api/chaos", json={"service": CAUSE, "fault": "latency"})
    assert res.status_code == 503 and "real system" in res.json()["detail"] and "sandbox for" not in res.text


def test_with_the_owners_switch_on_a_lab_run_reports_to_slack_with_the_real_rollback(api, backend, monkeypatch):
    import notify
    posted = []
    monkeypatch.setenv("SHERLOG_LAB_TO_SLACK", "on")
    monkeypatch.setenv("SHERLOG_SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T/B/x")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(notify, "post_slack", lambda message: posted.append(message))
    lab = api.post("/api/chaos", json={"service": CAUSE, "fault": "latency"}).json()["lab"]
    _stream(api.post("/api/chaos/investigate", json={"lab": lab}))
    api.post("/api/chaos/judge", json={"lab": lab})
    text = json.dumps(posted)
    assert len(posted) == 1 and "Real system: payments latency" in text
    assert "Root cause: `payments`" in text and "the outage stopped" in text


def test_without_the_switch_a_visitors_lab_run_never_reaches_slack(api, backend, monkeypatch):
    import notify
    monkeypatch.delenv("SHERLOG_LAB_TO_SLACK", raising=False)
    monkeypatch.setattr(notify, "post_slack", lambda message: pytest.fail("must not post"))
    lab = api.post("/api/chaos", json={"service": CAUSE, "fault": "latency"}).json()["lab"]
    _stream(api.post("/api/chaos/investigate", json={"lab": lab}))
    assert api.post("/api/chaos/judge", json={"lab": lab}).json()["events"][0]["proves"]


def test_with_shared_state_the_investigation_runs_in_the_background_and_is_polled(api, backend, monkeypatch):
    import notify
    lists = {}

    def redis(command):
        op, key = command[0], command[1]
        if op == "RPUSH":
            lists.setdefault(key, []).append(command[2])
            return len(lists[key])
        if op == "LRANGE":
            return lists.get(key, [])[command[2]:]
        return 1  # EXPIRE, and the live-run counters

    monkeypatch.setenv("KV_REST_API_URL", "https://r.example")
    monkeypatch.setenv("KV_REST_API_TOKEN", "t")
    monkeypatch.setattr(notify, "redis", redis)
    monkeypatch.setattr(app, "_in_background", lambda work: work())
    lab = api.post("/api/chaos", json={"service": CAUSE, "fault": "latency"}).json()["lab"]
    started = api.post("/api/chaos/investigate", json={"lab": lab})
    assert started.json() == {"polling": True}
    first = api.get("/api/chaos/agent", params={"lab": lab, "start": 0}).json()
    kinds = [e["type"] for e in first["events"]]
    assert kinds[0] == "lab" and "verdict" in kinds and kinds[-1] == "agent_end"
    assert first["events"][-2] == {"type": "lab", "phase": "rolling_back", "service": CAUSE}
    assert api.get("/api/chaos/agent", params={"lab": lab, "start": first["next"]}).json()["events"] == []


# --- Moriarty: a villain agent designs the outage; Sherlog investigates it blind -----------------------------------

import base64  # noqa: E402

import moriarty  # noqa: E402

PLAN = moriarty.Plan(CAUSE, "latency", "catalog", "memory", "You will never find me.")


def _duel(api, monkeypatch, answer):
    monkeypatch.setattr(moriarty, "design", lambda client, past: PLAN)
    monkeypatch.setattr(investigate, "incident_events", lambda inc, **_: _answering(answer)(inc))
    started = api.post("/api/moriarty", json={"model": "haiku"}).json()
    _stream(api.post("/api/chaos/investigate", json={"lab": started["lab"]}))
    return started, api.post("/api/chaos/judge", json={"lab": started["lab"]}).json()["events"]


def test_moriartys_plan_runs_with_its_decoy_and_stays_hidden_until_the_end(api, backend, monkeypatch):
    started, events = _duel(api, monkeypatch, CAUSE)
    claims = json.loads(base64.urlsafe_b64decode(started["lab"].split(".")[0]))
    assert started["taunt"] == "You will never find me." and "service" not in claims and "fault" not in claims
    assert backend.started == (CAUSE, "latency", {"service": "catalog", "kind": "memory"})
    truth = next(e for e in events if e["type"] == "truth")
    assert truth["root"] == CAUSE and truth["decoy"] == "catalog"
    assert events[-1] == {"type": "duel", "sherlog_won": True, "score": {"sherlog": 1, "moriarty": 0},
                          "decoy_kind": "memory", "handed_over": False, "suspect_right": True}
    assert app._runs_today["count"] == 1


def test_moriarty_wins_when_sherlog_names_a_victim(api, backend, monkeypatch):
    _, events = _duel(api, monkeypatch, "orders")
    assert events[-1]["sherlog_won"] is False and events[-1]["score"] == {"sherlog": 0, "moriarty": 1}


def test_duels_are_scored_and_remembered_in_redis_for_moriartys_next_plan(monkeypatch):
    import notify
    store = {}

    def redis(command):
        op, key, *rest = command
        if op == "LPUSH":
            store[key] = [rest[0], *store.get(key, [])]
        elif op == "LTRIM":
            store[key] = store[key][rest[0]:rest[1] + 1]
        elif op == "LRANGE":
            return store.get(key, [])[rest[0]:rest[1] + 1]
        elif op == "INCR":
            store[key] = int(store.get(key, 0)) + 1
            return store[key]
        elif op == "GET":
            return store.get(key)

    monkeypatch.setenv("KV_REST_API_URL", "https://r.example")
    monkeypatch.setenv("KV_REST_API_TOKEN", "t")
    monkeypatch.setattr(notify, "redis", redis)
    for k in range(moriarty.MAX_PAST + 2):
        score = app._record_duel({"service": CAUSE, "fault": "latency", "decoy": None}, k % 2 == 0)
    assert score == {"sherlog": 4, "moriarty": 3}
    past = app._past_duels()
    assert len(past) == moriarty.MAX_PAST and past[0]["sherlog_won"] is True  # newest first


def test_an_integrations_lab_run_never_reaches_the_owners_slack(api, backend, monkeypatch):
    import notify
    monkeypatch.setenv("SHERLOG_LAB_TO_SLACK", "on")
    monkeypatch.setenv("SHERLOG_SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T/B/x")
    monkeypatch.setenv("SHERLOG_PARTNER_KEY", "partner-secret")
    monkeypatch.setattr(notify, "post_slack", lambda message: pytest.fail("must not post"))
    site = {"x-sherlog-key": "partner-secret", "x-sherlog-site": "a.atlassian.net"}
    lab = api.post("/api/chaos", json={"service": CAUSE, "fault": "latency"}, headers=site).json()["lab"]
    _stream(api.post("/api/chaos/investigate", json={"lab": lab}, headers=site))
    assert api.post("/api/chaos/judge", json={"lab": lab}, headers=site).json()["events"][0]["proves"]


def test_the_labs_incident_says_every_service_measures_its_own_harm_so_the_harm_rule_applies():
    seen = []

    def agent(inc):
        seen.append(inc)
        yield from _answering(CAUSE)(inc)

    backend = ScriptedBackend()
    backend.start(CAUSE, "latency")
    list(chaoslab.investigate(backend, "lab1", agent))
    assert seen[0].self_measured
    assert investigate.HARM_NOT_SIZE in investigate.system_prompt(seen[0])
