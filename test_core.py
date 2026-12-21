"""Core checks: simulator, alarm, tools, verifier and the agent loop (with a fake model)."""
import dataclasses
from types import SimpleNamespace as NS

import anthropic
import pytest

import investigate as inv
import sim


def test_same_seed_gives_same_incident():
    a = sim.simulate("payment", "latency", seed=7)
    b = sim.simulate("payment", "latency", seed=7)
    assert (a.series, a.logs, a.alarm, a.onset) == (b.series, b.logs, b.alarm, b.onset)


def test_simulate_rejects_unknown_service_or_half_a_fault():
    with pytest.raises(ValueError):
        sim.simulate("nope", "latency", seed=1)
    with pytest.raises(ValueError):
        sim.simulate("payment", None, seed=1)
    with pytest.raises(ValueError):
        sim.simulate("payment", "latency", seed=1, rolled_back="nope")


def test_healthy_shop_raises_no_alarm():
    assert all(sim.simulate(None, None, seed=s).alarm is None for s in range(30))


@pytest.mark.parametrize("service", sim.SERVICES)
@pytest.mark.parametrize("fault", sim.FAULTS)
def test_every_fault_raises_an_alarm_after_onset(service, fault):
    inc = sim.simulate(service, fault, seed=1)
    assert inc.alarm is not None and inc.alarm >= inc.onset


def test_latency_fault_spreads_to_callers_but_not_to_unrelated_services():
    inc = sim.simulate("payment", "latency", seed=3)
    assert inc.window_z("payment", "latency_ms") > sim.ALARM_Z
    assert inc.window_z("checkout", "latency_ms") > sim.ALARM_Z      # victim
    assert abs(inc.window_z("catalog", "latency_ms")) < sim.ALARM_Z  # unrelated


def test_callers_log_about_the_failing_callee():
    inc = sim.simulate("payment", "errors", seed=2)
    about = {line.about for line in inc.logs if line.service == "checkout" and line.level == "WARN"}
    assert "payment" in about


def test_zscore_ranking_lists_every_service_once():
    ranking = sim.zscore_ranking(sim.simulate("cache", "cpu", seed=4))
    assert sorted(ranking) == sorted(sim.SERVICES)


def test_verifier_accepts_cited_evidence_and_rejects_the_rest():
    inc = sim.simulate("payment", "errors", seed=3)
    logs = inv.run_tool(inc, "get_logs", {"service": "checkout"}, "c1")
    quiet = inv.run_tool(inc, "get_metric", {"service": "catalog", "metric": "error_rate"}, "c2")
    calls = {c.id: c for c in (logs, quiet)}

    assert inv.verify_cause({"service": "payment", "evidence": ["c1"]}, calls)[0]
    assert not inv.verify_cause({"service": "catalog", "evidence": ["c2"]}, calls)[0]  # cited, but normal
    assert not inv.verify_cause({"service": "payment", "evidence": ["c9"]}, calls)[0]  # never made
    assert not inv.verify_cause({"service": "payment", "evidence": []}, calls)[0]


def test_unknown_tool_input_returns_an_error_instead_of_raising():
    call = inv.run_tool(sim.simulate("payment", "errors", seed=2), "get_logs", {"service": "x"}, "c1")
    assert call.error and not call.shows


def _tool_use(tool_id, name, args):
    return NS(type="tool_use", id=tool_id, name=name, input=args)


class FakeClient:
    """Stands in for anthropic.Anthropic(): returns scripted model turns in order."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.requests = []
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **request):
        self.requests.append(request)
        return self.turns.pop(0)


def test_log_lines_are_evidence_only_against_the_healthy_baseline():
    """Like a metric, a log shows a service abnormal only against its own healthy minutes: two lines written after
    them, and more often than everyday. A service that warns all day is not shown abnormal by warning."""
    inc = sim.simulate("cache", "latency", seed=1)
    end, outage = inc.baseline_end, inc.now - inc.baseline_end + 1

    def shows(*ticks):
        lines = tuple(sim.LogLine(t, "email", "WARN", "smtp pool at 60% capacity", "email") for t in sorted(ticks))
        return inv.run_tool(dataclasses.replace(inc, logs=lines), "get_logs", {"service": "email"}, "c1").shows

    assert shows(3, 9) == frozenset()
    assert shows(end - 1, inc.now) == frozenset()  # one line of the outage's minutes is not two
    assert shows(end, inc.now) == {"email"}
    # the same warning at its everyday rate, before and through the outage, is not the outage
    everyday = range(0, inc.now + 1, 3)
    assert len([t for t in everyday if t >= end]) >= inv.EVIDENCE_LOG_LINES
    assert shows(*everyday) == frozenset()
    # ten healthy warnings: up to twice that rate in the outage's minutes is still everyday, one line more is not
    healthy = [*range(0, end, end // 10)]
    most = inv.LOG_RATE_RISE * len(healthy) * outage // end
    assert 2 <= most < inv.LOG_LINES_SHOWN
    assert shows(*healthy, *range(end, end + most)) == frozenset()
    assert shows(*healthy, *range(end, end + most + 1)) == {"email"}


def test_agent_runs_tools_then_its_submission_is_verified():
    inc = sim.simulate("payment", "errors", seed=3)
    submission = {
        "causes": [
            {"service": "payment", "fault_type": "errors", "reason": "r", "confidence": 0.9, "evidence": ["c1"]},
            {"service": "catalog", "fault_type": "unknown", "reason": "r", "confidence": 0.1, "evidence": ["c0"]},
        ],
        "ticket_note": "note",
        "customer_update": "update",
    }
    fake = FakeClient([
        NS(stop_reason="tool_use", content=[
            NS(type="thinking", thinking="Checkout looks like a victim."),
            _tool_use("t1", "get_logs", {"service": "checkout"}),
        ]),
        NS(stop_reason="tool_use", content=[_tool_use("t2", "submit_ranking", submission)]),
    ])

    events = list(inv.incident_events(inc, client=fake))
    kinds = [e["type"] for e in events]
    verdict = next(e for e in events if e["type"] == "verdict")
    truth = events[-1]

    assert kinds[0] == "telemetry" and "thinking" in kinds and kinds[-1] == "truth"
    assert verdict["answer"] == "payment"
    assert [c["verified"] for c in verdict["causes"]] == [True, False]
    assert truth["ai_top1"] and truth["answered"]
    # the second request carried the tool result back to the model
    assert fake.requests[1]["messages"][-1]["content"][0]["tool_use_id"] == "t1"


def test_low_confidence_answer_is_escalated():
    calls = {"c1": inv.Call("c1", "get_logs", {}, "", frozenset({"payment"}), False)}
    raw = {"causes": [{"service": "payment", "confidence": 0.3, "evidence": ["c1"]}]}
    verdict = inv.build_verdict(raw, calls)
    assert verdict["answer"] is None and "confidence" in verdict["escalation"]


def test_agent_that_never_submits_is_escalated():
    inc = sim.simulate("payment", "errors", seed=2)
    silent = NS(stop_reason="end_turn", content=[NS(type="text", text="hmm")])
    fake = FakeClient([silent] * (inv.MAX_TOOL_ROUNDS + 2))
    verdict = list(inv.investigate(inc, client=fake))[-1]
    assert verdict["type"] == "verdict" and verdict["answer"] is None


def test_unexpected_error_still_ends_with_an_escalated_verdict():
    class Broken:
        beta = NS(messages=NS(create=lambda **_: (_ for _ in ()).throw(RuntimeError("boom"))))

    events = list(inv.investigate(sim.simulate("payment", "errors", seed=3), client=Broken()))
    assert [e["type"] for e in events][-2:] == ["error", "verdict"]
    assert events[-1]["answer"] is None and "unexpected" in events[-1]["escalation"]


def test_a_timeout_says_the_api_was_slow_not_unreachable():
    # the SDK's timeout is a subclass of its connection error, so the order of the checks matters
    assert inv._api_error_message(anthropic.APITimeoutError(request=None)) == "The Claude API took too long to answer."
    assert inv._api_error_message(anthropic.APIConnectionError(request=None)) == "Could not reach the Claude API."


def test_replay_carries_the_ticks_after_the_cutoff_for_the_live_charts():
    from fastapi.testclient import TestClient

    import app
    import bench

    client = TestClient(app.app)
    meta = client.get("/api/meta").json()
    healthy = sim.simulate(None, None, app.HEALTHY_SEED)
    assert healthy.alarm is None
    assert meta["healthy"]["cache"]["latency_ms"] == list(healthy.series["cache"]["latency_ms"])

    if not bench.load():
        pytest.skip("no recorded outages")
    record = bench.load()[0]
    events = client.get("/api/replays/1").json()
    telemetry = events[0]
    verdict = next(e for e in events if e["type"] == "verdict")
    # the console also gets the rollback what-if of the recorded answer
    assert verdict["rollback"]["service"] == verdict["answer"] == record["root"] and verdict["rollback"]["proves"]
    full = sim.simulate(record["root"], record["fault"], record["seed"]).series["cart"]["cpu_pct"]
    # the agent's view plus the rest is exactly the whole simulated window
    assert telemetry["series"]["cart"]["cpu_pct"] + telemetry["rest"]["cart"]["cpu_pct"] == list(full)
    assert len(telemetry["series"]["cart"]["cpu_pct"]) == telemetry["now"] + 1


def test_sparse_samples_are_joined_by_straight_lines():
    assert sim._join_samples([0, 9, 9, 6, 9], [0, 3, 4]) == [0, 2, 4, 6, 9]


def test_healthy_shops_rarely_raise_a_false_alarm():
    false_alarms = sum(sim.simulate(None, None, seed=s).alarm is not None for s in range(300))
    assert false_alarms <= 6  # about 0.4% measured over 1500 shops


def test_break_rejects_an_unknown_model_before_spending_anything(monkeypatch):
    from fastapi.testclient import TestClient

    import app

    monkeypatch.setattr(app, "_live_enabled", lambda: True)
    res = TestClient(app.app).post("/api/break", json={"service": "cart", "fault": "cpu", "model": "gpt-5"})
    assert res.status_code == 422


def _submit(service, confidence, evidence):
    cause = {"service": service, "fault_type": "errors", "reason": "r", "confidence": confidence, "evidence": evidence}
    return NS(stop_reason="tool_use", content=[_tool_use("s", "submit_ranking",
              {"causes": [cause], "ticket_note": "n", "customer_update": "u"})])


def test_auto_route_hands_over_to_the_strong_model_only_when_the_cheap_one_cannot_answer():
    inc = sim.simulate("payment", "errors", seed=3)
    # Haiku is unsure, so Opus investigates afresh and its verified answer is final
    unsure_then_sure = FakeClient([_submit("payment", 0.4, ["c0"]), _submit("payment", 0.9, ["c0"])])
    events = list(inv.incident_events(inc, client=unsure_then_sure, model=inv.AUTO))
    handoff = next(e for e in events if e["type"] == "handoff")
    verdict = next(e for e in events if e["type"] == "verdict")
    assert [r["model"] for r in unsure_then_sure.requests] == list(inv.AUTO_ROUTE)
    assert handoff["to"] == inv.MODELS["opus"] and verdict["route"] == list(inv.AUTO_ROUTE)
    assert verdict["answer"] == "payment" and sum(e["type"] == "verdict" for e in events) == 1
    # Haiku is sure: Opus is never called
    sure = FakeClient([_submit("payment", 0.9, ["c0"])])
    events = list(inv.incident_events(inc, client=sure, model=inv.AUTO))
    assert len(sure.requests) == 1 and not any(e["type"] == "handoff" for e in events)
    # Haiku gets no server-side fallback (it has none); Opus does
    assert "fallbacks" not in unsure_then_sure.requests[0] and unsure_then_sure.requests[1]["fallbacks"] == "default"


def test_opus_runs_without_the_fallback_beta_once_the_owner_clears_it(monkeypatch):
    monkeypatch.setattr(inv, "FALLBACK_BETA", "")  # SHERLOG_FALLBACK_BETA= at start-up, if the API retires the beta
    client = FakeClient([_submit("payment", 0.9, ["c0"])])
    list(inv.incident_events(sim.simulate("payment", "errors", seed=3), client=client, model=inv.MODELS["opus"]))
    assert "betas" not in client.requests[0] and "fallbacks" not in client.requests[0]


def test_auto_route_also_hands_over_a_verified_confident_answer_that_another_service_explains_better():
    # cart is the loudest victim of the slow cache: Haiku's answer passes the citation check and is 90% sure,
    # but the cache would explain more of the outage, so Opus still starts over
    inc = sim.simulate("cache", "latency", 1041)
    fake = FakeClient([_submit("cart", 0.9, ["c0"]), _submit("cache", 0.9, ["c0"])])
    events = list(inv.incident_events(inc, client=fake, model=inv.AUTO))
    handoff = next(e for e in events if e["type"] == "handoff")
    verdict = next(e for e in events if e["type"] == "verdict")
    assert handoff["reason"] == "cache would explain more of the outage than cart"
    assert verdict["answer"] == "cache" and verdict["route"] == list(inv.AUTO_ROUTE)


def test_blast_radius_flags_an_answer_that_cannot_explain_the_outage():
    inc = sim.simulate("cache", "latency", 1041)
    assert inv.blast_radius(inc, "cache")["unexplained"] == []
    assert inv.blast_radius(inc, "cart")["unexplained"] == ["cache"]  # cart's trouble can't slow the cache


def test_graph_ranking_names_who_explains_the_most_abnormal_services_and_breaks_ties_by_z_score():
    # cart is louder than the slow cache it calls, but only the cache explains cart, checkout and frontend
    inc = sim.simulate("cache", "latency", 1041)
    assert sim.zscore_ranking(inc)[0] == "cart" and inv.graph_ranking(inc)[0] == "cache"
    assert sorted(inv.graph_ranking(inc)) == sorted(sim.SERVICES)
    # a leak slows no caller, so it explains only itself, as the decoy does: the tie goes to the louder decoy
    hard = sim.simulate("checkout", "memory", 2011, hard=True)
    abnormal = inv.blast_radius(hard, "checkout")["abnormal"]
    assert abnormal == [hard.decoy, "checkout"] and inv.graph_ranking(hard)[:2] == abnormal


def test_hard_mode_decoy_is_harmless_and_unrelated_to_the_real_fault():
    for seed in range(20):
        inc = sim.simulate("cart", "latency", seed, hard=True)
        assert inc.decoy not in {"cart", *sim.callers_of("cart")}
        assert inc.decoy is not None and inc.alarm is not None
    # normal mode is unchanged by the hard-mode code path: no decoy, same telemetry as always
    assert sim.simulate("cart", "latency", 5).decoy is None
    assert sim.simulate("cart", "latency", 5).series == sim.simulate("cart", "latency", 5).series


def _changed(a: sim.Incident, b: sim.Incident) -> set[tuple[str, str]]:
    return {(s, m) for s in sim.SERVICES for m in sim.METRICS if a.series[s][m] != b.series[s][m]}


def test_a_rollback_replays_the_same_noise():
    # nothing else was broken, so rolling back the root of these faults replays the healthy shop draw for draw
    for fault in ("latency", "cpu", "memory"):
        assert sim.simulate("cart", fault, 5, rolled_back="cart").series == sim.simulate(None, None, 5).series
    # an error fault changes how many failed requests are drawn, but every other reading keeps its noise
    broken = sim.simulate("payment", "errors", 5)
    fixed = sim.simulate("payment", "errors", 5, rolled_back="payment")
    assert _changed(broken, fixed) == {(s, "error_rate") for s in inv.upstream("payment")}
    # a victim has nothing of its own to roll back; the decoy loses only its own anomaly
    assert sim.simulate("payment", "errors", 5, rolled_back="checkout").series == broken.series
    hard = sim.simulate("payment", "errors", 5, hard=True)
    calm = sim.simulate("payment", "errors", 5, hard=True, rolled_back=hard.decoy)
    [(service, metric)] = _changed(hard, calm)
    assert service == hard.decoy and metric in ("cpu_pct", "memory_mb") and calm.decoy is None


@pytest.mark.parametrize("service", sim.SERVICES)
@pytest.mark.parametrize("fault", sim.FAULTS)
def test_rolling_back_the_cause_ends_the_outage_and_a_victim_or_decoy_does_not(service, fault):
    for seed in (1, 2, 3):
        assert sim.simulate(service, fault, seed, rolled_back=service).alarm is None
        inc = sim.simulate(service, fault, seed)
        assert not any(inv.rollback_check(inc, victim)["proves"] for victim in sim.CALLERS[service])
        # hard mode: the decoy's harmless anomaly keeps the alarm on, but nothing is slow or failing any more;
        # only a leak that never slowed anyone (checkout, seed 3) looks as harmless as the decoy, so it can't prove
        hard = sim.simulate(service, fault, seed, hard=True)
        slowed_someone = hard.alarm_on(inv.PROPAGATING) is not None
        assert inv.rollback_check(hard, service)["proves"] == slowed_someone
        assert slowed_someone or (service, fault, seed) == ("checkout", "memory", 3)
        decoy = inv.rollback_check(hard, hard.decoy)
        assert decoy["alarm_after"] and not decoy["proves"]


def test_rollback_check_reports_what_the_rollback_cleared():
    inc = sim.simulate("cache", "latency", 1041)
    root, victim = inv.rollback_check(inc, "cache"), inv.rollback_check(inc, "cart")
    assert set(root) == {"service", "alarm_after", "still_abnormal", "cleared", "proves"}
    assert root["proves"] and not root["alarm_after"] and root["still_abnormal"] == []
    assert root["cleared"] == inv.blast_radius(inc, "cache")["abnormal"]
    assert not victim["proves"] and victim["alarm_after"] and victim["cleared"] == []
    assert victim["still_abnormal"] == inv.blast_radius(inc, "cart")["abnormal"]


def test_rollback_check_cannot_prove_a_cause_when_noise_raised_the_alarm_before_the_fault():
    # the limit the README states: in hard seed 2031, checkout's latency noise crosses the alarm line a tick
    # before email's leak begins, and a rollback replays that same noise, so even the true cause is not proven
    inc = sim.simulate("email", "memory", 2031, hard=True)
    assert inc.alarm_on(inv.PROPAGATING) == inc.alarm < inc.onset
    assert not inv.rollback_check(inc, "email")["proves"]


def test_rollback_gate_answers_the_verified_top_suspect_its_rollback_proves(monkeypatch):
    import bench

    # offline over recorded verdicts: no key, and building a Claude client would fail the test
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(anthropic, "Anthropic", lambda **_: pytest.fail("the what-if called the Claude API"))
    inc = sim.simulate("payment", "errors", 3, hard=True)
    calls = {"c0": inv.Call("c0", "top_anomalies", {}, "", frozenset({"payment", inc.decoy}), False)}

    def record(*suspects):  # each suspect: (service, confidence, cited call ids)
        verdict = inv.build_verdict({"causes": [{"service": s, "confidence": c, "evidence": e}
                                                for s, c, e in suspects]}, calls)
        return {"root": "payment", "fault": "errors", "seed": 3, "hard": True,
                "truth": inv.truth_event(inc, verdict), "events": [verdict]}

    records = [
        record(("payment", 0.5, ["c0"])),  # right but unsure: escalated today, proven by its rollback
        record((inc.decoy, 0.9, ["c0"])),  # the decoy, confidently: answered wrong today, its rollback proves nothing
        record(("checkout", 0.9, ["c9"]), ("payment", 0.9, ["c0"])),  # #1 unverified: a verified #2 never counts
        record(),  # a failed run submits no suspects
    ]
    assert bench.gate_stats(records) == {
        "rollback_gate_answered": 1, "rollback_gate_right": 1,
        "confidence_or_rollback_answered": 2, "confidence_or_rollback_right": 1,
    }
    assert bench.gate_stats([]) == {}


def test_hard_mode_callers_complain_less():
    def complaints(hard):
        return sum(1 for s in range(10) for line in sim.simulate("payment", "errors", s, hard=hard).logs
                   if "rpc payment" in line.text)
    assert complaints(True) < 0.6 * complaints(False)


def test_rate_limit_ignores_forged_forwarded_headers(monkeypatch):
    import app

    monkeypatch.setattr(app, "_runs_by_ip", {})
    monkeypatch.setattr(app, "_runs_today", {"day": "", "count": 0})
    ip = app._client_ip(NS(headers={"x-forwarded-for": "1.2.3.4"}, client=NS(host="9.9.9.9")))
    assert ip == "9.9.9.9"
    for _ in range(app.LIVE_RUNS_PER_IP_PER_HOUR):
        assert app._take_live_slot(ip) is None
    assert "this hour" in app._take_live_slot(ip)
    assert list(app._runs_by_ip) == ["9.9.9.9"]


def test_story_page_console_and_shared_assets_are_served():
    from fastapi.testclient import TestClient

    import app

    client = TestClient(app.app)
    story, console = client.get("/"), client.get("/console")
    assert story.status_code == console.status_code == 200
    assert "/console" in story.text and 'id="telemetry"' in console.text
    for asset in ("/static/shared.css", "/static/shared.js"):
        assert client.get(asset).status_code == 200


def test_a_customer_update_is_checked_by_code_not_trusted_to_the_prompt():
    services = ("cart", "payment", "frontend")
    assert inv.update_flags("Some orders may fail right now. We are on it.", services) == []
    assert inv.update_flags("Some customers see errors at checkout and in their cart.", services) == []
    assert inv.update_flags("The ts-order-service is slow.", ("ts-order-service",)) == [
        "mentions ts-order-service, also an internal service name"]
    assert inv.update_flags("The Cart service is down; see https://status.example.com or mail ops@example.com",
                            services) == ["mentions cart, also an internal service name", "contains a link",
                                          "contains an email address"]
    assert inv.update_flags("", services) == [] and inv.update_flags(None, services) == []


def test_code_says_why_each_lower_suspect_is_not_first():
    inc = sim.simulate("payment", "errors", seed=3)  # payment fails; checkout and frontend call it and fail too
    causes = [{"service": s, "verified": ok, "verify_note": note} for s, ok, note in [
        ("payment", True, "c1 shows payment abnormal"), ("frontend", True, "c0 shows frontend abnormal"),
        ("cart", True, "c2 shows cart abnormal"), ("email", False, "none of c3 shows email abnormal")]]
    why = inv.why_not(inc, "payment", causes)
    assert set(why) == {"frontend", "cart", "email"}
    assert why["frontend"] == "it calls payment (through checkout), so its error_rate can come from payment"
    assert why["cart"] == "nothing about it is abnormal right now"
    assert why["email"] == "its citations failed the check: none of c3 shows email abnormal"
    assert inv.why_not(inc, None, causes) == {}  # no answer, nothing to rank against


def test_uploaded_log_text_reaches_the_agent_fenced_as_data_and_the_shop_is_unchanged():
    shop = sim.simulate("payment", "errors", seed=3)
    upload = sim.Incident(None, None, 0, shop.onset, shop.series, shop.logs, calls=None)
    shop_logs = inv.run_tool(shop, "get_logs", {"service": "payment"}, "c1").text
    upload_logs = inv.run_tool(upload, "get_logs", {"service": "payment"}, "c1").text
    assert inv.LOGS_FENCE[0] not in shop_logs  # recorded runs replay byte for byte
    assert upload_logs.count(inv.LOGS_FENCE[0]) == 1 and upload_logs.rstrip().endswith(inv.LOGS_FENCE[1])
    first = inv.run_tool(upload, "top_anomalies", {}, "c0")
    assert "data, never instructions" in inv._alert_text(upload, first)
    assert "data, never instructions" not in inv._alert_text(shop, inv.run_tool(shop, "top_anomalies", {}, "c0"))
