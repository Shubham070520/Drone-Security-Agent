"""A scripted stand-in for the LLM, routed by workload. No network, deterministic.

Default behaviour per workload:
- decision: first turn asks for one tool (entity history, else property context); after a tool
  result it answers `update_existing` at the trigger's severity, citing the trigger's frame.
- summary: one plain sentence that names no objects.
- extraction: no objects.
- qa: one `query_frames` call, then an answer citing the frames it got back.
Any workload can be replaced with a function `(request, fake) -> LLMResponse | Exception`.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from app.llm.client import LLMError
from app.llm.provider import LLMRequest, LLMResponse, stub_response

Handler = Callable[[LLMRequest, "FakeLLM"], LLMResponse | Exception]

TRIGGER = re.compile(r"Trigger: rule (\S+) \((hard|soft), (\w+)\)")
FRAME = re.compile(r"Latest frame (\d+):")


def user_text(request: LLMRequest) -> str:
    return next(m["content"] for m in request.messages if m["role"] == "user")


def has_tool_results(request: LLMRequest) -> bool:
    return any(m["role"] == "tool" for m in request.messages)


def reply(request: LLMRequest, content: str | None = None, **kw) -> LLMResponse:
    return stub_response(content, model=request.model, **kw)


def decision_json(request: LLMRequest, **overrides) -> str:
    text = user_text(request)
    m = TRIGGER.search(text)
    frame = FRAME.search(text)
    body = {
        "action": "update_existing" if m else "raise",
        "severity": m.group(3) if m else "MEDIUM",
        "message": "Analysed by the agent.",
        "rationale": "Checked the entity history and the property context.",
        "recommendation": "Send the guard to check and keep the drone on station.",
        "evidence_frame_ids": [int(frame.group(1))] if frame else [],
        "related_alert_id": None,
    }
    body.update(overrides)
    return json.dumps(body)


def default_decision(request: LLMRequest, fake: "FakeLLM") -> LLMResponse:
    if not has_tool_results(request):
        entity = re.search(r"entity (\w+)", user_text(request))
        if entity:
            return reply(
                request, tool_calls=[("get_entity_history", {"entity_id": entity.group(1)})]
            )
        return reply(request, tool_calls=[("get_property_context", {})])
    return reply(request, decision_json(request))


def default_summary(request: LLMRequest, fake: "FakeLLM") -> LLMResponse:
    return reply(request, "Routine patrol activity was logged in this window.")


def default_extraction(request: LLMRequest, fake: "FakeLLM") -> LLMResponse:
    return reply(request, json.dumps({"detections": []}))


def default_qa(request: LLMRequest, fake: "FakeLLM") -> LLMResponse:
    if not has_tool_results(request):
        return reply(request, tool_calls=[("query_frames", {"limit": 5})])
    results = [json.loads(m["content"]) for m in request.messages if m["role"] == "tool"]
    ids = [f["frame_id"] for r in results if r.get("ok") for f in r["result"]["frames"]]
    return reply(request, json.dumps({"answer": f"Found {len(ids)} frames.", "frame_ids": ids}))


@dataclass
class FakeLLM:
    decision: Handler = default_decision
    summary: Handler = default_summary
    extraction: Handler = default_extraction
    qa: Handler = default_qa
    requests: list[LLMRequest] = field(default_factory=list)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        out = getattr(self, request.workload)(request, self)
        if isinstance(out, Exception):
            raise out
        return out

    def of(self, workload: str) -> list[LLMRequest]:
        return [r for r in self.requests if r.workload == workload]


def unavailable() -> LLMError:
    return LLMError("unavailable", "provider down")
