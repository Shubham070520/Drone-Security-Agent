"""Decision prompt v2 (task 8.6), with a scripted LLM (no network).

v2 tells the model which alerts are already open for a new object (the benchmark showed every
model opening a duplicate ladder alert under v1) and tells it when its tool rounds are used up
(v1 runs ended as `round_cap` instead).
"""

import pytest

from app.llm.prompts import decision_agent as prompt
from tests.agents.fakes import FakeLLM, decision_json, has_tool_results, reply, user_text
from tests.agents.test_decision_agent import DECISION, decisions, run


@pytest.fixture
def v2():
    before = prompt.VERSION
    prompt.use("decision-v2")
    yield
    prompt.use(before)


@pytest.fixture
def settings(make_settings):
    return make_settings(openrouter_api_key="k", decision_model=DECISION)


@pytest.fixture
def conn():
    from app.storage import db

    c = db.connect(":memory:")
    yield c
    c.close()


def novelty_requests(fake: FakeLLM):
    return [r for r in fake.of("decision") if "first sighting" in user_text(r)]


def test_v2_novelty_trigger_lists_the_alert_already_open(conn, prop, lexicon, settings, v2):
    fake = FakeLLM()
    run(conn, prop, lexicon, "mixed_emergency", fake, settings)
    [ladder] = [r for r in novelty_requests(fake) if "object.ladder" in user_text(r)][:1]
    text = user_text(ladder)
    assert "Alerts already open for this object" in text and "R-LADDER-NIGHT" in text
    assert "No alert is open" not in text
    assert "a second alert for the same thing is noise" in ladder.messages[0]["content"]


def test_v2_is_shipped_and_v1_wording_is_kept_for_the_benchmark(conn, prop, lexicon, settings):
    assert prompt.VERSION == "decision-v2"
    prompt.use("decision-v1")
    try:
        fake = FakeLLM()
        run(conn, prop, lexicon, "mixed_emergency", fake, settings)
    finally:
        prompt.use("decision-v2")
    [ladder] = [r for r in novelty_requests(fake) if "object.ladder" in user_text(r)][:1]
    assert "No alert is open for it." in user_text(ladder)


def tools_until_told_to_stop(request, fake):
    if any(m["role"] == "user" and "last round" in (m["content"] or "") for m in request.messages):
        return reply(request, decision_json(request))
    return reply(request, tool_calls=[("get_property_context", {})])


@pytest.mark.parametrize("version, status", [("decision-v1", "round_cap"), ("decision-v2", "ok")])
def test_last_round_note_lets_the_model_answer(conn, prop, lexicon, settings, version, status):
    before = prompt.VERSION
    prompt.use(version)
    try:
        fake = FakeLLM(decision=tools_until_told_to_stop)
        result = run(conn, prop, lexicon, "night_intrusion", fake, settings)
    finally:
        prompt.use(before)
    rows = [d for d in decisions(conn, result.run_id) if d["rule_id"] == "R-LOITER-NIGHT"]
    assert [r["status"] for r in rows] == [status]
    assert has_tool_results(fake.of("decision")[-1])
