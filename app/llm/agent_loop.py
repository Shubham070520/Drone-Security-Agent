"""The bounded tool-calling loop shared by the decision and Q&A agents (§4.5, §7.4, §7.7).

One call = one investigation on one pinned model:
- each model turn is checked against the pinned model (EC-LLM-09 -> `model_mismatch`);
- tool calls go through the `ToolExecutor` (allow-list, validation, caching); after
  `max_rounds` rounds of tools, another tool request ends the loop as `round_cap` (EC-AGENT-05);
- an error before the first response may switch to the fallback model (EC-ROUTE-06); after it,
  the investigation is aborted, never switched (EC-ROUTE-05);
- the final answer is validated with Pydantic; one repair turn, then `invalid_output`
  (EC-AGENT-10/11/14); a refusal ends it as `refused` (EC-LLM-11).
"""

from dataclasses import dataclass, field, replace
from typing import Any

from pydantic import BaseModel

from app.llm.client import LLMError
from app.llm.model_router import Investigation, ModelRouter
from app.llm.provider import LLMProvider, LLMRequest, LLMResponse, assistant, tool_result, user
from app.llm.response_validator import parse_output, repair_prompt
from app.llm.tool_executor import ToolExecutor


@dataclass
class LoopOutcome[T: BaseModel]:
    status: str  # ok | invalid_output | round_cap | refused | model_mismatch | llm_unavailable
    #              | model_unavailable
    value: T | None
    investigation: Investigation
    trace: list[dict] = field(default_factory=list)
    usage: list[dict] = field(default_factory=list)
    error: str | None = None
    rounds: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def model(self) -> str:
        return self.investigation.model


def usage_of(response: LLMResponse) -> dict[str, Any]:
    return {
        "model": response.model,
        "provider": response.provider,
        "input_tokens": response.input_tokens,
        "output_tokens": response.output_tokens,
        "cached_tokens": response.cached_tokens,
        "cost_usd": response.cost,
        "latency_ms": response.latency_ms,
        "finish_reason": response.finish_reason,
    }


async def run_tool_loop[T: BaseModel](
    provider: LLMProvider,
    router: ModelRouter,
    inv: Investigation,
    request: LLMRequest,
    executor: ToolExecutor,
    model_cls: type[T],
    *,
    max_rounds: int,
    last_round_note: str | None = None,
) -> LoopOutcome[T]:
    """`last_round_note`, if given, is sent with the results of the last allowed tool round,
    so the model answers instead of asking for more tools and ending as `round_cap`."""
    out: LoopOutcome[T] = LoopOutcome("running", None, inv, trace=executor.trace)
    repaired = False
    while True:
        try:
            response = await provider.complete(request)
        except LLMError as exc:
            if out.investigation.responses == 0:
                fallback = router.fallback(out.investigation)
                if fallback is not None:
                    out.notes.append(f"{out.investigation.model} failed ({exc.kind}); fell back")
                    out.investigation = fallback
                    request = replace(request, model=fallback.model)
                    continue
                return _end(out, "llm_unavailable", f"{exc.kind}: {exc.message}")
            return _end(out, "model_unavailable", f"{exc.kind}: {exc.message}")
        out.usage.append(usage_of(response))
        if not router.record_response(out.investigation, response.model):
            return _end(out, "model_mismatch", f"answered by {response.model}")
        if response.refused:
            return _end(out, "refused", response.refusal or "content filtered")

        if response.tool_calls:
            if out.rounds >= max_rounds:
                return _end(out, "round_cap", f"still calling tools after {max_rounds} rounds")
            out.rounds += 1
            results = executor.execute_all(response.tool_calls)
            note = [user(last_round_note)] if last_round_note and out.rounds >= max_rounds else []
            request = request.with_messages(
                [
                    *request.messages,
                    assistant(response),
                    *(tool_result(r.call_id, r.content) for r in results),
                    *note,
                ]
            )
            continue

        value, error = parse_output(response, model_cls)
        if value is not None:
            out.value = value
            return _end(out, "ok", None)
        if repaired:
            return _end(out, "invalid_output", error)
        repaired = True
        changes: dict[str, Any] = {}
        if response.truncated:
            changes["max_output_tokens"] = request.max_output_tokens * 2
        request = request.with_messages(
            [*request.messages, assistant(response), user(repair_prompt(error or "invalid"))],
            **changes,
        )


def _end[T: BaseModel](out: LoopOutcome[T], status: str, error: str | None) -> LoopOutcome[T]:
    out.status = status
    out.error = error
    return out
