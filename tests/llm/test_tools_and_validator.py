"""Tool executor, the seven tools, response validation and llm_calls recording."""

import asyncio
import json
from datetime import datetime

import pytest
from pydantic import BaseModel

from app.ingest.scenario_loader import load_scenario
from app.llm.client import LLMError
from app.llm.provider import LLMRequest, StubProvider, ToolCall, stub_response
from app.llm.recorder import RecordingProvider
from app.llm.response_validator import complete_validated, schema_for
from app.llm.tool_executor import ToolExecutor
from app.memory.dwell import DwellTracker
from app.memory.state import load_dwell, load_entities
from app.memory.tracker import EntityTracker
from app.models import Decision, Severity
from app.pipeline import run_scenario
from app.reasoning import tools as tools_module
from app.reasoning.alerts import AGENT_RULE_ID, AlertManager, load_alerts
from app.reasoning.rules import RuleEngine, load_rules
from app.reasoning.tools import TOOLS, ToolContext
from app.storage import db
from tests.conftest import SCENARIOS


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def ctx(conn, prop, lexicon) -> ToolContext:
    scenario = load_scenario(SCENARIOS / "night_intrusion.yaml", prop.tz)
    result = asyncio.run(run_scenario(conn, scenario, prop, lexicon))
    rules = load_rules(prop, lexicon)
    th = prop.thresholds
    return ToolContext(
        conn=conn,
        run_id=result.run_id,
        prop=prop,
        lexicon=lexicon,
        now=datetime(2026, 12, 16, 0, 2, tzinfo=prop.tz),
        engine=RuleEngine(rules, prop),
        dwell=DwellTracker(th.max_gap_s, th.max_unobserved_s, load_dwell(conn, result.run_id)),
        tracker=EntityTracker(prop, load_entities(conn, result.run_id)),
        alerts=AlertManager(
            conn, result.run_id, {r.id: r for r in rules}, load_alerts(conn, result.run_id)
        ),
    )


def call(name: str, args: dict | str, i: int = 0) -> ToolCall:
    raw = args if isinstance(args, str) else json.dumps(args)
    try:
        return ToolCall(f"c{i}", name, json.loads(raw), raw)
    except json.JSONDecodeError as exc:
        return ToolCall(f"c{i}", name, None, raw, f"invalid JSON arguments: {exc.msg}")


def result(r) -> dict:
    return json.loads(r.content)


# -- allow-lists ----------------------------------------------------------------


def test_workload_tool_sets(ctx) -> None:
    assert {s.name for s in ToolExecutor(ctx, "decision").specs()} == set(TOOLS)
    qa = {s.name for s in ToolExecutor(ctx, "qa").specs()}
    assert "raise_alert" not in qa and len(qa) == 6
    assert ToolExecutor(ctx, "summary").specs() == ()
    for spec in ToolExecutor(ctx, "decision").specs():
        assert spec.parameters["type"] == "object"


def test_ec_agent_01_02_unknown_and_forbidden_tools(ctx) -> None:
    assert (
        "unknown tool"
        in result(ToolExecutor(ctx, "decision").execute(call("delete_db", {})))["error"]
    )
    blocked = ToolExecutor(ctx, "qa").execute(call("raise_alert", {"severity": "LOW"}))
    assert not blocked.ok and "not allowed" in result(blocked)["error"]  # EC-INJ-04


def test_ec_agent_03_bad_arguments(ctx) -> None:
    ex = ToolExecutor(ctx, "decision")
    assert "invalid JSON" in result(ex.execute(call("query_frames", '{"zone": ')))["error"]
    assert "limit" in result(ex.execute(call("query_frames", {"limit": 500})))["error"]
    assert (
        "extra"
        in result(ex.execute(call("query_frames", {"colour_of_sky": "blue"})))["error"].lower()
    )


def test_ec_agent_04_repeat_calls_are_cached(ctx) -> None:
    ex = ToolExecutor(ctx, "decision")
    first = ex.execute(call("get_entity_history", {"entity_id": "P1"}))
    again = ex.execute(call("get_entity_history", {"entity_id": "P1"}, 1))
    assert first.ok and again.cached and again.content == first.content
    assert len(ex.trace) == 2


def test_ec_agent_07_a_crashing_tool_returns_an_error(ctx, monkeypatch) -> None:
    broken = TOOLS["get_property_context"].__class__(
        "get_property_context", "d", tools_module.NoArgs, lambda c, a: 1 / 0
    )
    ex = ToolExecutor(ctx, "decision", tools={**TOOLS, "get_property_context": broken})
    r = ex.execute(call("get_property_context", {}))
    assert not r.ok and "ZeroDivisionError" in result(r)["error"]


def test_ec_agent_08_large_results_are_truncated(ctx) -> None:
    ex = ToolExecutor(ctx, "decision", max_result_chars=200)
    r = result(ex.execute(call("query_frames", {"limit": 50})))
    assert r["truncated"] is True and r["omitted_chars"] > 0


def test_ec_agent_09_bad_time_ranges(ctx) -> None:
    ex = ToolExecutor(ctx, "decision")
    bad = ex.execute(
        call("query_frames", {"start": "2026-12-16T00:30:00", "end": "2026-12-16T00:10:00"})
    )
    assert not bad.ok and "start is after end" in result(bad)["error"]
    future = result(
        ex.execute(
            call("query_frames", {"start": "2026-12-16T00:00:00", "end": "2027-01-01T00:00:00"})
        )
    )
    times = [f["time"] for f in future["result"]["frames"]]
    assert times and max(times) <= "2026-12-16T00:02:00+05:30"  # never past `now`


# -- the seven tools ---------------------------------------------------------------


def test_query_frames_and_entity_history(ctx) -> None:
    ex = ToolExecutor(ctx, "decision")
    frames = result(ex.execute(call("query_frames", {"object": "person", "zone": "gate"})))[
        "result"
    ]
    assert frames["count"] == 4 and all(f["zone"] == "gate" for f in frames["frames"])
    history = result(ex.execute(call("get_entity_history", {"entity_id": "P1"})))["result"]
    assert history["label"] == "Person in dark hoodie" and history["attributes"]["clothing"] == [
        "dark hoodie"
    ]
    assert any(a["rule"] == "R-LOITER-NIGHT" for a in history["alerts"])
    assert not ex.execute(call("get_entity_history", {"entity_id": "P99"})).ok


def test_context_events_summaries_and_rules(ctx) -> None:
    ex = ToolExecutor(ctx, "decision")
    prop = result(ex.execute(call("get_property_context", {})))["result"]
    assert prop["night_window"] == {"start": "22:00", "end": "05:00"} and len(prop["zones"]) == 6
    events = result(ex.execute(call("get_recent_events", {"window_s": 300, "zone": "gate"})))[
        "result"
    ]
    assert any("loitering" in e["text"] for e in events["events"])
    assert result(ex.execute(call("get_summaries", {})))["result"] == {"summaries": []}
    rules = result(ex.execute(call("evaluate_rules", {"entity_id": "P1"})))["result"]
    assert rules["entity_id"] == "P1" and isinstance(rules["matching_rules"], list)


def test_raise_alert_opens_or_updates_but_obeys_the_guardrail(ctx) -> None:
    ex = ToolExecutor(ctx, "decision")
    new_alert = {
        "severity": "MEDIUM",
        "message": "Same person seen at perimeter and gate.",
        "rationale": "P1 at north fence 23:50 then gate 00:00.",
        "recommendation": "Keep the drone on the gate.",
        "zone": "gate",
        "entity_id": "P1",
    }
    # EC-INJ-02: a new alert must cite frames that exist in this run (999 doesn't).
    no_evidence = result(
        ex.execute(call("raise_alert", {**new_alert, "evidence_frame_ids": [999]}))
    )
    assert not no_evidence["ok"] and "evidence" in no_evidence["error"]
    opened = result(
        ex.execute(call("raise_alert", {**new_alert, "evidence_frame_ids": [1, 999, 1]}, 2))
    )["result"]
    agent_alert = ctx.alerts.alerts[opened["alert_id"]]
    assert agent_alert.rule_id == AGENT_RULE_ID and not agent_alert.hard
    assert agent_alert.evidence_frame_ids == [1]  # unknown IDs dropped, duplicates merged
    second = result(ex.execute(call("raise_alert", {**new_alert, "evidence_frame_ids": [2]}, 3)))
    assert not second["ok"] and "already opened" in second["error"]  # one per investigation

    [loiter] = [a for a in ctx.alerts.alerts.values() if a.rule_id == "R-LOITER-NIGHT"]
    updated = result(
        ex.execute(
            call(
                "raise_alert",
                {
                    "severity": "LOW",
                    "message": "m",
                    "rationale": "probably fine",
                    "recommendation": "none",
                    "related_alert_id": loiter.alert_id,
                },
                1,
            )
        )
    )["result"]
    assert updated["outcome"] in {"applied", "annotation_only"}
    assert loiter.severity == Severity.HIGH  # a hard alert's severity never drops


# -- response validation -------------------------------------------------------------


class Answer(BaseModel):
    verdict: str
    score: int


def _req(max_tokens: int = 100) -> LLMRequest:
    return LLMRequest(
        model="stub/model",
        messages=[{"role": "user", "content": "q"}],
        workload="decision",
        response_schema=schema_for(Answer),
        max_output_tokens=max_tokens,
    )


async def test_valid_and_fenced_json() -> None:
    stub = StubProvider([stub_response('{"verdict": "ok", "score": 3}')])
    assert (await complete_validated(stub, _req(), Answer)).value == Answer(verdict="ok", score=3)
    fenced = StubProvider([stub_response('```json\n{"verdict": "ok", "score": 1}\n```')])
    assert (await complete_validated(fenced, _req(), Answer)).ok


async def test_one_repair_with_the_error_message() -> None:
    stub = StubProvider(
        [stub_response('{"verdict": "ok"}'), stub_response('{"verdict": "ok", "score": 2}')]
    )
    out = await complete_validated(stub, _req(), Answer)
    assert out.ok and out.repaired and len(out.responses) == 2
    repair = stub.requests[1].messages
    assert repair[-2]["role"] == "assistant" and "score" in repair[-1]["content"]


async def test_ec_agent_10_invalid_twice_gives_up() -> None:
    stub = StubProvider([stub_response("not json"), stub_response("still not json")])
    out = await complete_validated(stub, _req(), Answer)
    assert not out.ok and "not valid JSON" in out.error and len(stub.requests) == 2


async def test_ec_agent_14_truncated_answer_retries_with_more_tokens() -> None:
    stub = StubProvider(
        [
            stub_response('{"verd', finish_reason="length"),
            stub_response('{"verdict": "ok", "score": 1}'),
        ]
    )
    out = await complete_validated(stub, _req(100), Answer)
    assert out.ok and stub.requests[1].max_output_tokens == 200


async def test_refusal_is_not_retried() -> None:
    stub = StubProvider([stub_response(None, finish_reason="content_filter")])
    out = await complete_validated(stub, _req(), Answer)
    assert not out.ok and out.error == "the model refused" and len(stub.requests) == 1


async def test_decision_schema_is_usable() -> None:
    schema = schema_for(Decision)
    assert schema.name == "Decision" and "action" in schema.schema["properties"]


# -- llm_calls (I6) --------------------------------------------------------------------


async def test_i6_one_row_per_request_success_or_failure(conn) -> None:
    run_id = db.create_run(conn, "s", "S", "live", None)
    stub = StubProvider(
        [
            stub_response("ok", model="anthropic/claude-haiku-5.5"),
            LLMError("credits", "insufficient credits", status=402),
        ]
    )
    rec = RecordingProvider(stub, conn)
    request = LLMRequest(
        model="anthropic/claude-haiku-5.5", messages=[], workload="summary", run_id=run_id
    )
    await rec.complete(request)
    with pytest.raises(LLMError):
        await rec.complete(request)
    rows = conn.execute("SELECT * FROM llm_calls ORDER BY id").fetchall()
    assert [r["status"] for r in rows] == ["ok", "credits"]
    assert (
        rows[0]["input_tokens"] == 10
        and rows[0]["cost_usd"] == 0.0
        and rows[0]["workload"] == "summary"
    )
    assert rows[1]["error"] == "insufficient credits" and rows[1]["run_id"] == run_id
