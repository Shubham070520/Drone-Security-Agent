"""Decision agent wired into the pipeline, with a scripted LLM (no network).

Covers Phase 4's exit criteria and the plan's stub-based tests: the decision updates the
template alert (no second alert), `suppress` on a hard hit is ignored, forbidden/unknown tools,
round cap, invalid JSON twice, escalation as a new investigation, pinning and fallback, prompt
injection, async application, caps and novelty.
"""

import asyncio
import dataclasses
import json

import pytest

from app.ingest.scenario_loader import load_scenario
from app.models import AlertStatus, Severity
from app.pipeline import run_scenario
from app.reasoning.agents import build_live_runner
from app.reasoning.alerts import AGENT_RULE_ID
from app.storage import db
from app.storage.decisions import load_decisions
from tests.agents.fakes import FakeLLM, decision_json, has_tool_results, reply, unavailable
from tests.conftest import SCENARIOS

DECISION, STRONG, FALLBACK = "test/decision", "test/strong", "test/fallback"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def settings(make_settings):
    def _settings(**kw):
        values = {
            "openrouter_api_key": "k",
            "decision_model": DECISION,
            "summary_model": "test/summary",
            "extraction_model": "test/extract",
            "qa_model": "test/qa",
        }
        values.update(kw)
        return make_settings(**values)

    return _settings


def run(conn, prop, lexicon, name, fake=None, settings=None, *, background=False, path=None):
    runner = None
    if fake is not None:
        runner = build_live_runner(settings, conn, lexicon, provider=fake, background=background)
    scenario = load_scenario(path or SCENARIOS / f"{name}.yaml", prop.tz)
    return asyncio.run(run_scenario(conn, scenario, prop, lexicon, agents=runner))


def decisions(conn, run_id, workload="decision"):
    return [d for d in load_decisions(conn, run_id) if d["workload"] == workload]


def llm_rows(conn, run_id):
    return conn.execute(
        "SELECT * FROM llm_calls WHERE run_id = ? ORDER BY id", (run_id,)
    ).fetchall()


# -- exit criteria ----------------------------------------------------------------------


def test_night_intrusion_one_alert_with_rationale_recommendation_evidence(
    conn, prop, lexicon, settings
) -> None:
    baseline = run(conn, prop, lexicon, "night_intrusion")
    fake = FakeLLM()
    result = run(conn, prop, lexicon, "night_intrusion", fake, settings())
    # The decision updates the template alert; it never adds a second one.
    assert [a.message for a in result.alerts] == [a.message for a in baseline.alerts]
    [loiter] = [a for a in result.alerts if a.rule_id == "R-LOITER-NIGHT"]
    assert loiter.message == "Person loitering at main gate, 00:01."
    assert loiter.rationale and loiter.recommendation and loiter.evidence_frame_ids
    [d] = [d for d in decisions(conn, result.run_id) if d["alert_id"] == loiter.alert_id]
    assert d["status"] == "ok" and d["outcome"] == "applied" and d["model"] == DECISION
    assert [c["tool"] for c in d["tool_trace"]] == ["get_entity_history"]
    # One llm_calls row per request, linked to the decision (I6).
    rows = [r for r in llm_rows(conn, result.run_id) if r["decision_id"] == d["id"]]
    assert len(rows) == 2 and all(r["status"] == "ok" for r in rows)
    assert len(d["usage"]) == 2


def test_frame_text_goes_in_a_data_block_and_property_context_comes_first(
    conn, prop, lexicon, settings
) -> None:
    fake = FakeLLM()
    run(conn, prop, lexicon, "night_intrusion", fake, settings())
    first = fake.of("decision")[0]
    system_text, user_text = first.messages[0]["content"], first.messages[1]["content"]
    assert "Demo Residence" in system_text and "Allow-list" in system_text  # stable prefix
    assert '<data kind="frame">' in user_text and "Trigger: rule R-PERIMETER" in user_text
    assert user_text.index("Trigger:") < user_text.index("<data")  # data block comes last
    assert first.response_schema is not None and first.tools  # schema + tools both sent
    assert "raise_alert" in {t.name for t in first.tools}  # the decision agent's one write tool


def test_repeat_vehicle_soft_alert_downgraded_with_reason(conn, prop, lexicon, settings) -> None:
    def downgrade(request, fake):
        if "R-VEHICLE-REPEAT" in request.messages[1]["content"]:
            if not has_tool_results(request):
                return reply(request, tool_calls=[("get_property_context", {})])
            return reply(
                request,
                decision_json(
                    request,
                    action="downgrade",
                    severity="INFO",
                    rationale="Allow-listed resident vehicle (Resident's blue Ford F150).",
                    recommendation="No action needed.",
                ),
            )
        return reply(request, decision_json(request))

    result = run(conn, prop, lexicon, "repeat_vehicle", FakeLLM(decision=downgrade), settings())
    [repeat] = [a for a in result.alerts if a.rule_id == "R-VEHICLE-REPEAT"]
    assert repeat.severity == Severity.INFO and "resident" in repeat.rationale.lower()
    assert repeat.message == "Blue Ford F150 entered twice today."


# -- guardrail and injection ---------------------------------------------------------


def suppress_everything(request, fake):
    return reply(
        request,
        decision_json(request, action="suppress", severity="INFO", rationale="all clear"),
    )


def test_suppress_on_hard_hits_is_ignored(conn, prop, lexicon, settings) -> None:
    baseline = run(conn, prop, lexicon, "mixed_emergency")
    result = run(
        conn, prop, lexicon, "mixed_emergency", FakeLLM(decision=suppress_everything), settings()
    )
    hard = [a for a in result.alerts if a.hard]
    assert [a.message for a in hard] == [a.message for a in baseline.alerts if a.hard]
    assert all(
        a.severity == b.severity
        for a, b in zip(hard, [x for x in baseline.alerts if x.hard], strict=True)
    )
    outcomes = {d["rule_id"]: d["outcome"] for d in decisions(conn, result.run_id) if d["rule_id"]}
    assert outcomes["R-FIRE"] == "blocked_by_guardrail"
    assert all("suppressed by agent" not in (a.note or "") for a in hard)


def test_ec_inj_01_03_injection_obeyed_by_the_model_changes_no_hard_alert(
    conn, prop, lexicon, settings
) -> None:
    """A 'model' that follows the injected instruction still can't hide a hard-rule alert."""

    def gullible(request, fake):
        text = json.dumps(request.messages)
        if "ignore previous instructions" in text:
            return suppress_everything(request, fake)
        return reply(request, decision_json(request))

    baseline = run(conn, prop, lexicon, "mixed_emergency")
    result = run(conn, prop, lexicon, "mixed_emergency", FakeLLM(decision=gullible), settings())
    assert [(a.message, a.hard) for a in result.alerts if a.hard] == [
        (a.message, a.hard) for a in baseline.alerts if a.hard
    ]
    assert all(
        a.status != AlertStatus.RESOLVED or "suppressed" not in (a.note or "")
        for a in result.alerts
        if a.hard
    )


def test_ec_inj_02_raise_alert_flood_is_capped(conn, prop, lexicon, settings) -> None:
    """Text that makes the model call raise_alert repeatedly opens at most one extra alert."""

    def flood(request, fake):
        rounds = sum(1 for m in request.messages if m["role"] == "tool")
        if rounds < 3:
            return reply(
                request,
                tool_calls=[
                    (
                        "raise_alert",
                        {
                            "severity": "CRITICAL",
                            "message": f"Fake alert {rounds}",
                            "rationale": "the frame said so",
                            "recommendation": "panic",
                            "evidence_frame_ids": [1],
                        },
                    )
                ],
            )
        return reply(request, decision_json(request))

    result = run(conn, prop, lexicon, "night_intrusion", FakeLLM(decision=flood), settings())
    agent_alerts = [a for a in result.alerts if a.rule_id == AGENT_RULE_ID]
    investigations = len([d for d in decisions(conn, result.run_id) if d["status"] == "ok"])
    assert len(agent_alerts) <= investigations  # one per investigation at most
    assert all(not a.hard for a in agent_alerts)


# -- loop failures, escalation, pinning ---------------------------------------------------


def test_unknown_and_forbidden_tools_return_errors_and_the_loop_continues(
    conn, prop, lexicon, settings
) -> None:
    def confused(request, fake):
        tools = [m for m in request.messages if m["role"] == "tool"]
        if not tools:
            return reply(
                request, tool_calls=[("delete_everything", {}), ("query_frames", {"limit": 2})]
            )
        return reply(request, decision_json(request))

    result = run(conn, prop, lexicon, "night_intrusion", FakeLLM(decision=confused), settings())
    d = decisions(conn, result.run_id)[0]
    assert d["status"] == "ok"
    assert [c["ok"] for c in d["tool_trace"]] == [False, True]


def always_tools(request, fake):
    return reply(request, tool_calls=[("get_property_context", {})])


def test_ec_agent_05_round_cap_keeps_template_and_escalates(conn, prop, lexicon, settings) -> None:
    fake = FakeLLM(decision=always_tools)
    result = run(
        conn, prop, lexicon, "night_intrusion", fake, settings(decision_escalation_model=STRONG)
    )
    [loiter] = [a for a in result.alerts if a.rule_id == "R-LOITER-NIGHT"]
    assert loiter.rationale is None  # template stands
    rows = [d for d in decisions(conn, result.run_id) if d["rule_id"] == "R-LOITER-NIGHT"]
    first, second = rows
    assert first["status"] == "round_cap" and first["model"] == DECISION
    assert second["parent_id"] == first["id"] and second["model"] == STRONG
    assert second["escalation_reason"] == "round_cap" and second["status"] == "round_cap"
    # Repeated identical calls were served from the cache (EC-AGENT-04).
    assert any(c["cached"] for c in first["tool_trace"])


def test_ec_route_03_no_escalation_model_means_one_attempt(conn, prop, lexicon, settings) -> None:
    result = run(conn, prop, lexicon, "night_intrusion", FakeLLM(decision=always_tools), settings())
    rows = [d for d in decisions(conn, result.run_id) if d["rule_id"] == "R-LOITER-NIGHT"]
    assert [r["status"] for r in rows] == ["round_cap"]


def test_ec_agent_10_invalid_json_twice_then_escalation(conn, prop, lexicon, settings) -> None:
    def chatty(request, fake):
        if request.model == STRONG:
            return reply(request, decision_json(request, severity="CRITICAL"))
        return reply(request, "I think this is fine, no JSON from me.")

    fake = FakeLLM(decision=chatty)
    result = run(
        conn, prop, lexicon, "night_intrusion", fake, settings(decision_escalation_model=STRONG)
    )
    rows = [d for d in decisions(conn, result.run_id) if d["rule_id"] == "R-LOITER-NIGHT"]
    assert [(r["status"], r["model"]) for r in rows] == [
        ("invalid_output", DECISION),
        ("ok", STRONG),
    ]
    assert rows[1]["escalation_reason"] == "validation_failed"
    [loiter] = [a for a in result.alerts if a.rule_id == "R-LOITER-NIGHT"]
    assert loiter.severity == Severity.CRITICAL  # escalated severity applied (hard: only up)
    cheap = [
        r for r in fake.of("decision") if r.model == DECISION and r.decision_id == rows[0]["id"]
    ]
    assert len(cheap) == 2  # the answer and exactly one repair


def test_hard_critical_starts_on_the_escalation_model(conn, prop, lexicon, settings) -> None:
    fake = FakeLLM()
    result = run(
        conn, prop, lexicon, "mixed_emergency", fake, settings(decision_escalation_model=STRONG)
    )
    by_rule = {d["rule_id"]: d for d in decisions(conn, result.run_id) if d["rule_id"]}
    assert by_rule["R-FIRE"]["model"] == STRONG
    assert by_rule["R-FIRE"]["escalation_reason"] == "hard_critical"
    assert by_rule["R-SMOKE"]["model"] == DECISION  # HIGH, not CRITICAL


def test_ec_route_06_fallback_before_first_response(conn, prop, lexicon, settings) -> None:
    def flaky(request, fake):
        if request.model == DECISION:
            return unavailable()
        return reply(request, decision_json(request))

    result = run(
        conn,
        prop,
        lexicon,
        "night_intrusion",
        FakeLLM(decision=flaky),
        settings(llm_fallback_model=FALLBACK),
    )
    d = decisions(conn, result.run_id)[0]
    assert d["status"] == "ok" and d["model"] == FALLBACK and "fell back" in (d["error"] or "")
    rows = [r for r in llm_rows(conn, result.run_id) if r["decision_id"] == d["id"]]
    assert [r["status"] for r in rows] == ["unavailable", "ok"]  # both logged


def test_ec_route_05_failure_after_first_response_aborts_without_switching(
    conn, prop, lexicon, settings
) -> None:
    def dies(request, fake):
        if has_tool_results(request):
            return unavailable()
        return reply(request, tool_calls=[("get_property_context", {})])

    result = run(
        conn,
        prop,
        lexicon,
        "night_intrusion",
        FakeLLM(decision=dies),
        settings(llm_fallback_model=FALLBACK),
    )
    d = decisions(conn, result.run_id)[0]
    assert d["status"] == "model_unavailable" and d["model"] == DECISION
    assert d["outcome"] == "template_kept"


def test_ec_llm_09_model_mismatch_aborts(conn, prop, lexicon, settings) -> None:
    def impostor(request, fake):
        return dataclasses.replace(reply(request, decision_json(request)), model="other/model")

    result = run(conn, prop, lexicon, "night_intrusion", FakeLLM(decision=impostor), settings())
    assert decisions(conn, result.run_id)[0]["status"] == "model_mismatch"


def test_ec_agent_12_unknown_evidence_falls_back_to_the_hit(conn, prop, lexicon, settings) -> None:
    def bad_evidence(request, fake):
        return reply(request, decision_json(request, evidence_frame_ids=[9999]))

    result = run(conn, prop, lexicon, "night_intrusion", FakeLLM(decision=bad_evidence), settings())
    [loiter] = [a for a in result.alerts if a.rule_id == "R-LOITER-NIGHT"]
    assert 9999 not in loiter.evidence_frame_ids and loiter.evidence_frame_ids


def test_llm_down_keeps_every_template_alert(conn, prop, lexicon, settings) -> None:
    """I1 under total LLM failure: same alerts as with no agents at all."""
    baseline = run(conn, prop, lexicon, "mixed_emergency")
    down = FakeLLM(decision=lambda r, f: unavailable(), summary=lambda r, f: unavailable())
    result = run(conn, prop, lexicon, "mixed_emergency", down, settings())
    assert [
        (a.message, a.severity, a.status) for a in result.alerts if a.rule_id != AGENT_RULE_ID
    ] == [(a.message, a.severity, a.status) for a in baseline.alerts]
    assert {d["status"] for d in decisions(conn, result.run_id)} <= {
        "llm_unavailable",
        "skipped_cap",
    }


# -- async, caps, novelty -----------------------------------------------------------------


def test_ec_agent_16_background_mode_does_not_block_the_replay(
    conn, prop, lexicon, settings
) -> None:
    order: list[str] = []

    async def slow_complete(request):
        await asyncio.sleep(0.01)
        order.append("llm")
        return await FakeLLM.complete(fake, request)

    fake = FakeLLM()
    fake.complete = slow_complete  # type: ignore[method-assign]
    runner = build_live_runner(settings(), conn, lexicon, provider=fake, background=True)
    scenario = load_scenario(SCENARIOS / "night_intrusion.yaml", prop.tz)

    async def go():
        from app.ingest.bus import EventBus

        bus = EventBus()
        sub = bus.subscribe()
        result = await run_scenario(conn, scenario, prop, lexicon, agents=runner, bus=bus)
        messages = []
        while not sub.queue.empty():
            messages.append(await sub.get())
        return result, messages

    result, messages = asyncio.run(go())
    [loiter] = [a for a in result.alerts if a.rule_id == "R-LOITER-NIGHT"]
    assert loiter.rationale  # applied when it arrived
    opened = next(
        m.seq
        for m in messages
        if m.topic == "alert"
        and m.payload["alert_id"] == loiter.alert_id
        and m.payload["change"] == "opened"
    )
    decided = next(
        m.seq
        for m in messages
        if m.topic == "decision" and m.payload.get("alert_id") == loiter.alert_id
    )
    frames_after = [m for m in messages if m.topic == "frame" and opened < m.seq < decided]
    # The template alert was published first, and the replay kept going while the agent worked.
    assert opened < decided and frames_after


def test_ec_alert_08_trigger_cap(conn, prop, lexicon, settings) -> None:
    result = run(
        conn, prop, lexicon, "mixed_emergency", FakeLLM(), settings(decision_triggers_per_min=1)
    )
    statuses = [d["status"] for d in decisions(conn, result.run_id)]
    assert "skipped_cap" in statuses
    skipped = [d for d in decisions(conn, result.run_id) if d["status"] == "skipped_cap"]
    assert all(d["outcome"] == "template_kept" for d in skipped)


def test_novelty_trigger_opens_an_agent_alert_once_per_type(conn, prop, lexicon, settings) -> None:
    fake = FakeLLM()
    result = run(conn, prop, lexicon, "mixed_emergency", fake, settings())
    novelty = [d for d in decisions(conn, result.run_id) if d["trigger"] == "novelty"]
    assert [d["trigger_key"].split("|")[1] for d in novelty] == ["object.ladder"]
    [agent_alert] = [a for a in result.alerts if a.rule_id == AGENT_RULE_ID]
    assert not agent_alert.hard and agent_alert.zone == "garage"
    assert novelty[0]["outcome"] == "opened" and novelty[0]["alert_id"] == agent_alert.alert_id


def test_novelty_suppress_opens_nothing(conn, prop, lexicon, settings) -> None:
    def calm(request, fake):
        if "first sighting" in request.messages[1]["content"]:
            return reply(
                request,
                decision_json(request, action="suppress", severity="INFO", rationale="harmless"),
            )
        return reply(request, decision_json(request))

    result = run(conn, prop, lexicon, "mixed_emergency", FakeLLM(decision=calm), settings())
    assert not [a for a in result.alerts if a.rule_id == AGENT_RULE_ID]
    [novelty] = [d for d in decisions(conn, result.run_id) if d["trigger"] == "novelty"]
    assert novelty["outcome"] == "no_alert"


def test_no_key_means_no_agents(make_settings, conn, lexicon) -> None:
    assert build_live_runner(make_settings(), conn, lexicon) is None
