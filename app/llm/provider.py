"""Provider-independent LLM interface (architecture §7.1, tasks 3.2 and 3.4).

Business logic builds an `LLMRequest`, calls `LLMProvider.complete`, and gets an `LLMResponse`.
No OpenRouter request or response object leaves this module and `client.py`.

- `OpenRouterProvider` maps to and from OpenRouter's chat-completions format.
- `StubProvider` returns scripted responses, for tests and pre-computed runs.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol

from app.llm.client import LLMError, OpenRouterClient

Message = dict[str, Any]


# -- internal request / response ----------------------------------------------


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema


@dataclass(frozen=True)
class ResponseSchema:
    name: str
    schema: dict[str, Any]
    strict: bool = True


@dataclass(frozen=True)
class LLMRequest:
    model: str
    messages: list[Message]
    workload: str
    tools: tuple[ToolSpec, ...] = ()
    response_schema: ResponseSchema | None = None
    max_output_tokens: int = 1024
    temperature: float | None = None
    fallback_models: tuple[str, ...] = ()  # single-shot calls only; never mid-investigation
    # Bookkeeping, never sent to the model:
    run_id: int | None = None
    decision_id: int | None = None

    def with_messages(self, messages: list[Message], **changes: Any) -> "LLMRequest":
        return replace(self, messages=messages, **changes)


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] | None  # None if the model sent invalid JSON
    raw_arguments: str = ""
    parse_error: str | None = None


@dataclass(frozen=True)
class LLMResponse:
    content: str | None
    tool_calls: tuple[ToolCall, ...]
    model: str
    provider: str | None
    finish_reason: str | None
    input_tokens: int
    output_tokens: int
    cached_tokens: int | None = None
    cost: float | None = None  # USD, when reported
    latency_ms: int = 0
    generation_id: str | None = None
    refusal: str | None = None

    @property
    def refused(self) -> bool:
        return bool(self.refusal) or self.finish_reason == "content_filter"

    @property
    def truncated(self) -> bool:
        return self.finish_reason == "length"


class LLMProvider(Protocol):
    async def complete(self, request: LLMRequest) -> LLMResponse: ...


# -- message helpers (the only message shapes business logic should build) ------


def system(text: str) -> Message:
    return {"role": "system", "content": text}


def user(text: str) -> Message:
    return {"role": "user", "content": text}


def assistant(response: LLMResponse) -> Message:
    """Echo a model turn back into the history unchanged (keeps tool-call ids intact)."""
    message: Message = {"role": "assistant", "content": response.content}
    if response.tool_calls:
        message["tool_calls"] = [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.name, "arguments": c.raw_arguments},
            }
            for c in response.tool_calls
        ]
    return message


def tool_result(call_id: str, content: str) -> Message:
    return {"role": "tool", "tool_call_id": call_id, "content": content}


# -- OpenRouter -------------------------------------------------------------------


class OpenRouterProvider:
    def __init__(self, client: OpenRouterClient, *, data_collection: str = "deny") -> None:
        self.client = client
        self.data_collection = data_collection

    def build_body(self, req: LLMRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": req.model,
            "messages": req.messages,
            # `max_tokens`, not `max_completion_tokens`: with require_parameters, OpenRouter only
            # routes to providers that list every sent parameter, and for Claude 5.5 only Azure
            # lists `max_completion_tokens` while all of them list `max_tokens` (live test, A11).
            "max_tokens": req.max_output_tokens,
        }
        if req.temperature is not None:
            body["temperature"] = req.temperature
        if req.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in req.tools
            ]
            body["tool_choice"] = "auto"
            # No `parallel_tool_calls`: no Claude 5.5 provider lists it, so with
            # require_parameters it matches no endpoint. Parallel calls are the default anyway.
        if req.response_schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": req.response_schema.name,
                    "strict": req.response_schema.strict,
                    "schema": req.response_schema.schema,
                },
            }
        if req.fallback_models:
            body["models"] = [req.model, *req.fallback_models]
        body["provider"] = {
            # Tools / schema are only soft preferences unless this is set (§7.3).
            "require_parameters": bool(req.tools or req.response_schema),
            "allow_fallbacks": True,
            "data_collection": self.data_collection,
        }
        return body

    async def complete(self, request: LLMRequest) -> LLMResponse:
        data, latency_ms = await self.client.chat(self.build_body(request))
        return parse_chat_response(data, latency_ms)


def parse_chat_response(data: dict[str, Any], latency_ms: int = 0) -> LLMResponse:
    """OpenRouter chat-completions JSON -> LLMResponse. Raises LLMError('malformed')."""
    try:
        choice = data["choices"][0]
        message = choice.get("message") or {}
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError("malformed", "response has no choices", status=200) from exc

    content = message.get("content")
    if isinstance(content, list):  # content parts
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    calls = []
    for raw in message.get("tool_calls") or []:
        fn = raw.get("function") or {}
        raw_args = fn.get("arguments") or ""
        try:
            args = json.loads(raw_args) if raw_args else {}
            error = None if isinstance(args, dict) else "arguments must be a JSON object"
            args = args if isinstance(args, dict) else None
        except json.JSONDecodeError as exc:
            args, error = None, f"invalid JSON arguments: {exc.msg}"
        calls.append(
            ToolCall(
                id=str(raw.get("id") or ""),
                name=str(fn.get("name") or ""),
                arguments=args,
                raw_arguments=raw_args if isinstance(raw_args, str) else json.dumps(raw_args),
                parse_error=error,
            )
        )
    usage = data.get("usage") or {}
    details = usage.get("prompt_tokens_details") or {}
    return LLMResponse(
        content=content,
        tool_calls=tuple(calls),
        model=str(data.get("model") or ""),
        provider=data.get("provider"),
        finish_reason=choice.get("finish_reason"),
        input_tokens=int(usage.get("prompt_tokens") or 0),
        output_tokens=int(usage.get("completion_tokens") or 0),
        cached_tokens=details.get("cached_tokens"),
        cost=_total_cost(usage),
        latency_ms=latency_ms,
        generation_id=data.get("id"),
        refusal=message.get("refusal") or None,
    )


def _total_cost(usage: dict[str, Any]) -> float | None:
    """USD actually spent on the call.

    With BYOK (`is_byok: true`) `usage.cost` is only OpenRouter's fee (often 0); the provider
    bills `cost_details.upstream_inference_cost` to the user's own key (live finding, A11).
    """
    cost = usage.get("cost")
    upstream = (usage.get("cost_details") or {}).get("upstream_inference_cost")
    if usage.get("is_byok") and upstream is not None:
        return float(cost or 0) + float(upstream)
    return cost


# -- stub ---------------------------------------------------------------------------

Script = LLMResponse | LLMError | Callable[[LLMRequest], LLMResponse]


@dataclass
class StubProvider:
    """Returns scripted responses in order; records every request it receives."""

    script: list[Script] = field(default_factory=list)
    requests: list[LLMRequest] = field(default_factory=list)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if not self.script:
            raise LLMError("unavailable", "stub script exhausted")
        step = self.script.pop(0)
        if isinstance(step, LLMError):
            raise step
        if callable(step):
            return step(request)
        return step


def stub_response(
    content: str | None = None,
    *,
    tool_calls: list[tuple[str, dict[str, Any] | str]] | None = None,
    model: str = "stub/model",
    finish_reason: str | None = None,
) -> LLMResponse:
    """Convenience builder: tool_calls as [(name, args-dict-or-raw-json), ...]."""
    calls = []
    for i, (name, args) in enumerate(tool_calls or []):
        raw = args if isinstance(args, str) else json.dumps(args)
        try:
            parsed = json.loads(raw)
            error = None
        except json.JSONDecodeError as exc:
            parsed, error = None, f"invalid JSON arguments: {exc.msg}"
        calls.append(ToolCall(f"call_{i}", name, parsed, raw, error))
    reason: Literal["tool_calls", "stop"] = "tool_calls" if calls else "stop"
    return LLMResponse(
        content=content,
        tool_calls=tuple(calls),
        model=model,
        provider="stub",
        finish_reason=finish_reason or reason,
        input_tokens=10,
        output_tokens=5,
        cost=0.0,
    )
