"""Pydantic validation of model output, with one repair retry (architecture §4.5, §7.7; task 3.8).

Validation is mandatory even when the endpoint promises strict JSON Schema. On failure the model
gets one chance to fix its answer, told exactly what was wrong; a cut-off answer (finish reason
"length") is retried with a larger token limit (EC-AGENT-14). Then we give up and the caller
keeps its deterministic result.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from app.llm.provider import LLMProvider, LLMRequest, LLMResponse, ResponseSchema, assistant, user

_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


@dataclass
class Validated[T: BaseModel]:
    value: T | None
    error: str | None
    responses: list[LLMResponse] = field(default_factory=list)
    repaired: bool = False

    @property
    def ok(self) -> bool:
        return self.value is not None


def schema_for(model_cls: type[BaseModel], name: str | None = None) -> ResponseSchema:
    return ResponseSchema(name=name or model_cls.__name__, schema=model_cls.model_json_schema())


# Validation-only keywords: Pydantic checks them on the answer, so they're not sent. Google's
# structured outputs reject a schema with bounds like these as having "too many states" (found by
# the Phase 8 benchmark: every Gemini extraction call failed with 400).
_UNSENT_KEYWORDS = frozenset(
    {
        "default",
        "title",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "minItems",
        "maxItems",
        "minLength",
        "maxLength",
        "pattern",
        "format",
    }
)


def strict_schema_for(model_cls: type[BaseModel], name: str | None = None) -> ResponseSchema:
    """A schema strict structured outputs accept: `$ref`s inlined, every property required,
    no extra properties, no defaults, titles or value bounds. Pydantic still validates the
    answer, bounds included."""
    raw = model_cls.model_json_schema()
    defs = raw.pop("$defs", {})

    def fix(node: Any) -> Any:
        if isinstance(node, list):
            return [fix(n) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return fix(defs[node["$ref"].rsplit("/", 1)[-1]])
        out = {}
        for k, v in node.items():
            if k == "properties":  # field names, not keywords: keep every one
                out[k] = {field: fix(schema) for field, schema in v.items()}
            elif k not in _UNSENT_KEYWORDS:
                out[k] = fix(v)
        if out.get("type") == "object" and "properties" in out:
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        return out

    return ResponseSchema(name=name or model_cls.__name__, schema=fix(raw))


def parse_output[T: BaseModel](
    response: LLMResponse, model_cls: type[T]
) -> tuple[T | None, str | None]:
    if response.refused:
        return None, "the model refused"
    if response.truncated:
        return None, "the answer was cut off (too long)"
    text = (response.content or "").strip()
    if not text:
        return None, "the answer was empty"
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, f"not valid JSON ({exc.msg} at position {exc.pos})"
    try:
        return model_cls.model_validate(data), None
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'root'}: {e['msg']}" for e in exc.errors()
        )
        return None, f"does not match the schema ({problems})"


def repair_prompt(error: str) -> str:
    return (
        f"Your previous answer was invalid: {error}. Reply again with only a JSON object that "
        "matches the required schema, and nothing else."
    )


async def complete_validated[T: BaseModel](
    provider: LLMProvider, request: LLMRequest, model_cls: type[T], *, repairs: int = 1
) -> Validated[T]:
    """Ask, validate, and repair at most `repairs` times."""
    responses: list[LLMResponse] = []
    current = request
    error: str | None = None
    for attempt in range(repairs + 1):
        response = await provider.complete(current)
        responses.append(response)
        value, error = parse_output(response, model_cls)
        if value is not None:
            return Validated(value, None, responses, repaired=attempt > 0)
        if response.refused:
            break  # asking again won't help
        messages = [*current.messages, assistant(response), user(repair_prompt(error or "invalid"))]
        changes = {}
        if response.truncated:
            changes["max_output_tokens"] = current.max_output_tokens * 2
        current = current.with_messages(messages, **changes)
    return Validated(None, error, responses)
