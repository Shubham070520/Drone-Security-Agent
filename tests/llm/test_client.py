"""OpenRouter client + provider mapping against documented responses (EC-LLM-01..12)."""

import json
import logging

import httpx
import pytest
import respx
from pydantic import SecretStr

from app.llm.client import LLMError, OpenRouterClient
from app.llm.provider import (
    LLMRequest,
    OpenRouterProvider,
    ResponseSchema,
    ToolSpec,
    parse_chat_response,
)
from tests.llm import payloads

BASE = "https://openrouter.ai/api/v1"
KEY = "sk-or-v1-test-secret-key"
URL = f"{BASE}/chat/completions"


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
def sleeps() -> Sleeps:
    return Sleeps()


@pytest.fixture
def provider(sleeps):
    client = OpenRouterClient(SecretStr(KEY), BASE, max_retries=2, backoff_s=1, sleep=sleeps)
    return OpenRouterProvider(client)


def req(**kw) -> LLMRequest:
    return LLMRequest(
        model=payloads.MODEL, messages=[{"role": "user", "content": "hi"}], workload="qa", **kw
    )


# -- request body ---------------------------------------------------------------


def test_body_for_tools_and_schema(provider) -> None:
    body = provider.build_body(
        req(
            tools=(ToolSpec("get_x", "d", {"type": "object", "properties": {}}),),
            response_schema=ResponseSchema("Decision", {"type": "object"}),
            temperature=0.2,
        )
    )
    assert body["max_tokens"] == 1024 and body["temperature"] == 0.2
    assert "max_completion_tokens" not in body
    assert body["tools"][0] == {
        "type": "function",
        "function": {
            "name": "get_x",
            "description": "d",
            "parameters": {"type": "object", "properties": {}},
        },
    }
    # parallel_tool_calls would match no Claude 5.5 provider under require_parameters.
    assert body["tool_choice"] == "auto" and "parallel_tool_calls" not in body
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "Decision", "strict": True, "schema": {"type": "object"}},
    }
    assert body["provider"] == {
        "require_parameters": True,
        "allow_fallbacks": True,
        "data_collection": "deny",
    }
    assert "models" not in body  # no model fallback unless asked (pinned investigations)


def test_plain_body_has_no_hard_requirements(provider) -> None:
    body = provider.build_body(req(fallback_models=("x/y",)))
    assert body["provider"]["require_parameters"] is False
    assert body["models"] == [payloads.MODEL, "x/y"]
    assert "tools" not in body and "response_format" not in body


# -- happy paths ----------------------------------------------------------------


@respx.mock
async def test_plain_answer_maps_to_llm_response(provider) -> None:
    route = respx.post(URL).mock(return_value=httpx.Response(200, json=payloads.chat("hi there")))
    r = await provider.complete(req())
    assert (r.content, r.model, r.finish_reason) == ("hi there", payloads.MODEL, "stop")
    assert (r.input_tokens, r.output_tokens, r.cached_tokens, r.cost) == (120, 30, 100, 0.00054)
    assert r.generation_id == "gen-123" and r.tool_calls == ()
    sent = route.calls.last.request
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    assert sent.headers["x-openrouter-title"] == "Drone Security Analyst Agent"
    assert json.loads(sent.content)["model"] == payloads.MODEL


@respx.mock
async def test_tool_calls_are_parsed(provider) -> None:
    calls = [
        payloads.tool_call("query_frames", {"zone": "gate"}, "c1"),
        payloads.tool_call("get_entity_history", '{"entity_id": "P1"', "c2"),  # broken JSON
    ]
    respx.post(URL).mock(
        return_value=httpx.Response(200, json=payloads.chat(None, calls, "tool_calls"))
    )
    r = await provider.complete(req())
    good, bad = r.tool_calls
    assert (good.id, good.name, good.arguments, good.parse_error) == (
        "c1",
        "query_frames",
        {"zone": "gate"},
        None,
    )
    assert bad.arguments is None and "invalid JSON" in bad.parse_error
    assert bad.raw_arguments == '{"entity_id": "P1"'


@respx.mock
async def test_refusal_and_truncation_flags(provider) -> None:
    respx.post(URL).mock(
        side_effect=[
            httpx.Response(200, json=payloads.chat(None, refusal="I can't help with that")),
            httpx.Response(200, json=payloads.chat("", finish_reason="length")),
        ]
    )
    assert (await provider.complete(req())).refused
    assert (await provider.complete(req())).truncated


def test_content_parts_are_joined() -> None:
    body = payloads.chat()
    body["choices"][0]["message"]["content"] = [
        {"type": "text", "text": "a"},
        {"type": "text", "text": "b"},
    ]
    assert parse_chat_response(body).content == "ab"


def test_byok_cost_includes_upstream_inference() -> None:
    # Live finding: with BYOK, usage.cost is OpenRouter's fee (0) and the provider's charge
    # is in cost_details.upstream_inference_cost.
    body = payloads.chat()
    body["usage"] = {
        "prompt_tokens": 13,
        "completion_tokens": 5,
        "cost": 0,
        "is_byok": True,
        "cost_details": {"upstream_inference_cost": 7.6e-05},
    }
    assert parse_chat_response(body).cost == pytest.approx(7.6e-05)
    body["usage"] = {"prompt_tokens": 13, "completion_tokens": 5, "cost": 0.0002}
    assert parse_chat_response(body).cost == pytest.approx(0.0002)  # credits: cost as reported


# -- errors ------------------------------------------------------------------------


@respx.mock
@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (401, payloads.error(401, "invalid key", "authentication"), "auth"),  # EC-LLM-01
        (
            402,
            payloads.error(402, "insufficient credits", "payment_required"),
            "credits",
        ),  # EC-LLM-02
        (
            403,
            payloads.error(403, "flagged", "content_policy_violation"),
            "content_filter",
        ),  # EC-LLM-11
        (403, payloads.error(403, "budget exceeded"), "forbidden"),
        (400, payloads.error(400, "bad param"), "bad_request"),
    ],
)
async def test_non_retryable_errors(provider, sleeps, status, body, kind) -> None:
    route = respx.post(URL).mock(return_value=httpx.Response(status, json=body))
    with pytest.raises(LLMError) as exc:
        await provider.complete(req())
    assert exc.value.kind == kind and exc.value.status == status
    assert route.call_count == 1 and sleeps.calls == []


@respx.mock
async def test_ec_llm_03_rate_limit_honours_retry_after(provider, sleeps) -> None:
    route = respx.post(URL).mock(
        side_effect=[
            httpx.Response(
                429, json=payloads.error(429, "slow down"), headers={"Retry-After": "2"}
            ),
            httpx.Response(200, json=payloads.chat("ok")),
        ]
    )
    assert (await provider.complete(req())).content == "ok"
    assert route.call_count == 2 and sleeps.calls == [2.0]


@respx.mock
async def test_retry_after_is_capped(provider, sleeps) -> None:
    respx.post(URL).mock(
        side_effect=[
            httpx.Response(503, json=payloads.error(503, "busy"), headers={"Retry-After": "3600"}),
            httpx.Response(200, json=payloads.chat("ok")),
        ]
    )
    await provider.complete(req())
    assert sleeps.calls == [30.0]


@respx.mock
async def test_ec_llm_04_retries_are_bounded(provider, sleeps) -> None:
    route = respx.post(URL).mock(return_value=httpx.Response(502, json=payloads.error(502, "down")))
    with pytest.raises(LLMError) as exc:
        await provider.complete(req())
    assert exc.value.kind == "unavailable"
    assert route.call_count == 3 and sleeps.calls == [1, 2]  # exponential backoff


@respx.mock
async def test_ec_llm_05_timeouts_and_connection_errors_retry(provider, sleeps) -> None:
    respx.post(URL).mock(
        side_effect=[
            httpx.ReadTimeout("slow"),
            httpx.ConnectError("nope"),
            httpx.Response(200, json=payloads.chat("ok")),
        ]
    )
    assert (await provider.complete(req())).content == "ok"
    assert len(sleeps.calls) == 2


@respx.mock
@pytest.mark.parametrize("body", [payloads.error(502, "upstream died"), payloads.error_in_choice()])
async def test_ec_llm_06_error_inside_http_200(provider, sleeps, body) -> None:
    route = respx.post(URL).mock(return_value=httpx.Response(200, json=body))
    with pytest.raises(LLMError) as exc:
        await provider.complete(req())
    assert exc.value.kind == "upstream_error" and route.call_count == 1


@respx.mock
async def test_ec_llm_07_malformed_bodies(provider) -> None:
    respx.post(URL).mock(
        side_effect=[
            httpx.Response(200, content=b"<html>oops</html>"),
            httpx.Response(200, json={"id": "x", "choices": []}),
        ]
    )
    for _ in range(2):
        with pytest.raises(LLMError) as exc:
            await provider.complete(req())
        assert exc.value.kind == "malformed"


@respx.mock
async def test_ec_llm_08_missing_usage_is_fine(provider) -> None:
    body = payloads.chat("ok")
    del body["usage"]
    respx.post(URL).mock(return_value=httpx.Response(200, json=body))
    r = await provider.complete(req())
    assert (r.input_tokens, r.cost, r.cached_tokens) == (0, None, None)


async def test_missing_key_fails_before_any_request() -> None:
    client = OpenRouterClient(None, BASE)
    with pytest.raises(LLMError) as exc:
        await OpenRouterProvider(client).complete(req())
    assert exc.value.kind == "auth"
    await client.aclose()


@respx.mock
async def test_models_catalogue_needs_no_key() -> None:
    route = respx.get(f"{BASE}/models").mock(
        return_value=httpx.Response(200, json={"data": payloads.catalogue()})
    )
    client = OpenRouterClient(None, BASE)
    models = await client.list_models()
    assert len(models) == 4 and "authorization" not in route.calls.last.request.headers
    await client.aclose()


@respx.mock
async def test_i5_key_never_in_errors_or_logs(provider, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    respx.post(URL).mock(return_value=httpx.Response(500, json=payloads.error(500, "boom")))
    with pytest.raises(LLMError) as exc:
        await provider.complete(req())
    assert KEY not in str(exc.value) and KEY not in repr(exc.value)
    assert KEY not in caplog.text
