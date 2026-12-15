"""OpenRouter response bodies shaped exactly as documented (see app/llm/README.md).

These are hand-built from the docs, not captured traffic; `tests/llm/test_live.py` (opt-in)
checks the same parsing against the real API.
"""

import json

MODEL = "anthropic/claude-sonnet-5.5"


def chat(
    content: str | None = "hello",
    tool_calls: list[dict] | None = None,
    finish_reason: str = "stop",
    refusal: str | None = None,
    model: str = MODEL,
) -> dict:
    message: dict = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    if refusal is not None:
        message["refusal"] = refusal
    return {
        "id": "gen-123",
        "object": "chat.completion",
        "created": 1765800000,
        "model": model,
        "choices": [{"index": 0, "finish_reason": finish_reason, "message": message}],
        "usage": {
            "prompt_tokens": 120,
            "completion_tokens": 30,
            "total_tokens": 150,
            "cost": 0.00054,
            "prompt_tokens_details": {"cached_tokens": 100},
        },
    }


def tool_call(name: str, arguments: dict | str, call_id: str = "call_1") -> dict:
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": raw}}


def error(code: int, message: str, error_type: str | None = None) -> dict:
    body: dict = {"error": {"code": code, "message": message}}
    if error_type:
        body["error"]["metadata"] = {"error_type": error_type}
    return body


def error_in_choice() -> dict:
    body = chat(content="partial", finish_reason="error")
    body["choices"][0]["error"] = {"code": 502, "message": "provider stopped mid-generation"}
    return body


def catalogue() -> list[dict]:
    def model(mid: str, params: list[str], modalities: list[str]) -> dict:
        return {
            "id": mid,
            "supported_parameters": params,
            "architecture": {"input_modalities": modalities},
            "context_length": 1000000,
            "pricing": {"prompt": "0.0000001", "completion": "0.0000005"},
        }

    full = ["tools", "tool_choice", "response_format", "structured_outputs"]
    return [
        model("anthropic/claude-haiku-5.5", full, ["text", "image"]),
        model("anthropic/claude-sonnet-5.5", full, ["text", "image"]),
        model("anthropic/claude-opus-5.5", full, ["text", "image"]),
        model("vendor/text-only", ["temperature"], ["text"]),
    ]
