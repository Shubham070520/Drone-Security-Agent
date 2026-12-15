"""Opt-in live smoke test against the real OpenRouter API (costs a fraction of a cent).

    $env:OPENROUTER_API_KEY = "..."; $env:DECISION_MODEL = "anthropic/claude-sonnet-5.5"
    pytest -m live

Excluded from the default run and CI (`addopts = -m 'not live'`). Verifies Phase 3's exit
criterion: one real tool-calling round trip that writes `llm_calls` rows.
"""

import os

import pytest
from pydantic import SecretStr

from app.llm.client import OpenRouterClient
from app.llm.provider import (
    LLMRequest,
    OpenRouterProvider,
    ToolSpec,
    assistant,
    system,
    tool_result,
    user,
)
from app.llm.recorder import RecordingProvider
from app.storage import db

pytestmark = pytest.mark.live

KEY = os.environ.get("OPENROUTER_API_KEY")
MODEL = os.environ.get("DECISION_MODEL")


@pytest.mark.skipif(not (KEY and MODEL), reason="set OPENROUTER_API_KEY and DECISION_MODEL")
async def test_live_tool_round_trip() -> None:
    conn = db.connect(":memory:")
    client = OpenRouterClient(
        SecretStr(KEY), os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    )
    provider = RecordingProvider(OpenRouterProvider(client), conn)
    tool = ToolSpec(
        "get_zone_status",
        "Current status of one property zone.",
        {"type": "object", "properties": {"zone": {"type": "string"}}, "required": ["zone"]},
    )
    messages = [
        system("You check zones using tools. Answer in one short sentence."),
        user("Is anyone at the main gate? Use the tool with zone 'gate'."),
    ]
    try:
        first = await provider.complete(
            LLMRequest(
                model=MODEL,
                messages=messages,
                workload="decision",
                tools=(tool,),
                max_output_tokens=300,
            )
        )
        assert first.tool_calls, f"expected a tool call, got: {first.content!r}"
        call = first.tool_calls[0]
        assert call.name == "get_zone_status" and call.arguments == {"zone": "gate"}
        messages += [
            assistant(first),
            tool_result(call.id, '{"people": 1, "note": "person in dark hoodie"}'),
        ]
        second = await provider.complete(
            LLMRequest(
                model=MODEL,
                messages=messages,
                workload="decision",
                tools=(tool,),
                max_output_tokens=300,
            )
        )
        assert second.content and second.input_tokens > 0
        rows = conn.execute("SELECT status, model, cost_usd FROM llm_calls").fetchall()
        assert [r["status"] for r in rows] == ["ok", "ok"]
        print("models:", [r["model"] for r in rows], "cost:", [r["cost_usd"] for r in rows])
    finally:
        await client.aclose()
        conn.close()
