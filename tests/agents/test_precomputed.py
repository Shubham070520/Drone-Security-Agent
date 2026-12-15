"""Pre-computed runs: record once with a model, replay with no LLM calls (task 4.8)."""

import asyncio
import json

import pytest

from app.ingest.scenario_loader import load_scenario
from app.memory.summaries import load_summaries
from app.pipeline import run_scenario
from app.reasoning.agents import build_live_runner, build_replay_runner
from app.reasoning.alerts import AGENT_RULE_ID
from app.reasoning.precomputed import PrecomputedError, PrecomputedStore, load_precomputed
from app.storage import db
from app.storage.decisions import load_decisions
from tests.agents.fakes import FakeLLM, decision_json, reply
from tests.conftest import SCENARIOS


@pytest.fixture
def settings(make_settings):
    return make_settings(
        openrouter_api_key="k",
        decision_model="test/decision",
        summary_model="test/summary",
        extraction_model="test/extract",
    )


def record(prop, lexicon, settings, name, fake=None):
    conn = db.connect(":memory:")
    store = PrecomputedStore(name)
    runner = build_live_runner(settings, conn, lexicon, provider=fake or FakeLLM(), record=store)
    scenario = load_scenario(SCENARIOS / f"{name}.yaml", prop.tz)
    result = asyncio.run(run_scenario(conn, scenario, prop, lexicon, agents=runner))
    return conn, result, store


def replay(prop, lexicon, settings, name, store):
    conn = db.connect(":memory:")
    conn.execute(
        "INSERT INTO runs (scenario_id, mode, status, started_at) VALUES ('x', 'live', 'done', 'x')"
    )
    runner = build_replay_runner(settings, store)
    scenario = load_scenario(SCENARIOS / f"{name}.yaml", prop.tz)
    result = asyncio.run(
        run_scenario(conn, scenario, prop, lexicon, agents=runner, mode="precomputed")
    )
    return conn, result


def view(alerts):
    return [
        (a.rule_id, a.message, a.severity, a.status, a.rationale, a.recommendation) for a in alerts
    ]


@pytest.mark.parametrize("name", ["night_intrusion", "mixed_emergency", "repeat_vehicle"])
def test_replay_reproduces_the_recorded_run_without_llm_calls(
    prop, lexicon, settings, tmp_path, name
) -> None:
    rec_conn, recorded, store = record(prop, lexicon, settings, name)
    path = tmp_path / f"{name}.json"
    store.save(path)
    conn, replayed = replay(prop, lexicon, settings, name, PrecomputedStore.load(path))
    assert view(replayed.alerts) == view(recorded.alerts)
    assert conn.execute("SELECT COUNT(*) FROM llm_calls").fetchone()[0] == 0
    rows = load_decisions(conn, replayed.run_id)
    assert rows and {r["source"] for r in rows} == {"precomputed"}
    assert all(r["tool_trace"] is not None for r in rows if r["status"] == "ok")
    texts = [(r["kind"], r["text"]) for r in load_summaries(conn, replayed.run_id)]
    assert texts == [(r["kind"], r["text"]) for r in load_summaries(rec_conn, recorded.run_id)]


def test_raise_alert_effects_are_replayed(prop, lexicon, settings, tmp_path) -> None:
    def opens_one(request, fake):
        if "R-LOITER-NIGHT" in request.messages[1]["content"] and not any(
            m["role"] == "tool" for m in request.messages
        ):
            return reply(
                request,
                tool_calls=[
                    (
                        "raise_alert",
                        {
                            "severity": "MEDIUM",
                            "message": "Same person walked the north fence earlier.",
                            "rationale": "Frames 1-2 at the fence.",
                            "recommendation": "Check the north fence.",
                            "zone": "perimeter_north",
                            "evidence_frame_ids": [1, 2],
                        },
                    )
                ],
            )
        return reply(request, decision_json(request))

    _, recorded, store = record(
        prop, lexicon, settings, "night_intrusion", FakeLLM(decision=opens_one)
    )
    _, replayed = replay(prop, lexicon, settings, "night_intrusion", store)
    agent = [a for a in replayed.alerts if a.rule_id == AGENT_RULE_ID]
    assert [a.message for a in agent] == ["Same person walked the north fence earlier."]
    assert view(replayed.alerts) == view(recorded.alerts)


def test_ec_pre_01_recording_from_other_prompts_is_refused(tmp_path) -> None:
    store = PrecomputedStore("x")
    store.stamp = {**store.stamp, "prompts": {**store.stamp["prompts"], "decision": "decision-v0"}}
    path = tmp_path / "x.json"
    store.save(path)
    with pytest.raises(PrecomputedError, match="re-record"):
        PrecomputedStore.load(path)
    with pytest.raises(PrecomputedError, match="no recording"):
        load_precomputed("nope", tmp_path)


def test_ec_pre_02_missing_decision_keeps_the_template(prop, lexicon, settings) -> None:
    _, recorded, store = record(prop, lexicon, settings, "night_intrusion")
    store.decisions.clear()
    conn, replayed = replay(prop, lexicon, settings, "night_intrusion", store)
    [loiter] = [a for a in replayed.alerts if a.rule_id == "R-LOITER-NIGHT"]
    assert loiter.rationale is None
    rows = load_decisions(conn, replayed.run_id)
    assert rows and all(r["status"] == "no_recording" for r in rows)
    assert all(r["outcome"] == "template_kept" for r in rows)


def test_bundled_recordings_match_the_current_prompts() -> None:
    """Every committed recording must load (EC-PRE-01); re-record after a prompt change."""
    from app.reasoning.precomputed import PRECOMPUTED_DIR

    for path in sorted(PRECOMPUTED_DIR.glob("*.json")):
        store = PrecomputedStore.load(path)
        assert store.scenario_id == path.stem
        json.dumps(store.to_json())
