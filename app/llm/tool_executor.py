"""Execute only approved application tools (architecture §4.5, task 3.7).

The model only *asks* for tool calls. For each one we:
- refuse tools that don't exist or aren't allowed for this workload (EC-AGENT-01/02),
- reject arguments that aren't valid JSON or don't validate against the tool's Pydantic model
  (EC-AGENT-03),
- return a cached result for an exact repeat (EC-AGENT-04),
- turn any exception into an error result instead of crashing the loop (EC-AGENT-07),
- cap result size with a "truncated" note (EC-AGENT-08).

Results are JSON wrapped as `{"ok": ..., "result" | "error": ...}`. Several calls in one turn run
one after another and come back in call order (EC-AGENT-06). Tools are short SQLite reads on the
pipeline's own connection, so they run inline rather than in threads.
"""

import json
import logging
from dataclasses import dataclass

from pydantic import ValidationError

from app.llm.provider import ToolCall, ToolSpec
from app.reasoning.tools import ALLOWED, TOOLS, ToolContext, ToolDef, ToolError, dumps

logger = logging.getLogger(__name__)
MAX_RESULT_CHARS = 8000


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    name: str
    ok: bool
    content: str  # JSON text sent back to the model as the tool message
    cached: bool = False


class ToolExecutor:
    def __init__(
        self,
        ctx: ToolContext,
        workload: str,
        *,
        tools: dict[str, ToolDef] | None = None,
        max_result_chars: int = MAX_RESULT_CHARS,
    ) -> None:
        self.ctx = ctx
        self.workload = workload
        self.tools = tools if tools is not None else TOOLS
        self.allowed = ALLOWED.get(workload, frozenset()) & set(self.tools)
        self.max_result_chars = max_result_chars
        self._cache: dict[tuple[str, str], str] = {}
        self.trace: list[dict] = []  # every call, for the decisions table / agent-trace panel

    def specs(self) -> tuple[ToolSpec, ...]:
        return tuple(
            ToolSpec(t.name, t.description, t.schema())
            for name, t in self.tools.items()
            if name in self.allowed
        )

    def execute(self, call: ToolCall) -> ToolResult:
        result = self._execute(call)
        self.trace.append(
            {
                "call_id": call.id,
                "tool": call.name,
                "arguments": call.arguments if call.arguments is not None else call.raw_arguments,
                "ok": result.ok,
                "cached": result.cached,
                "result": result.content,
            }
        )
        return result

    def execute_all(self, calls: tuple[ToolCall, ...] | list[ToolCall]) -> list[ToolResult]:
        return [self.execute(c) for c in calls]

    def _execute(self, call: ToolCall) -> ToolResult:
        tool = self.tools.get(call.name)
        if tool is None:
            return self._error(call, f"unknown tool '{call.name}'")
        if call.name not in self.allowed:
            return self._error(call, f"tool '{call.name}' is not allowed here")
        if call.parse_error or call.arguments is None:
            return self._error(call, call.parse_error or "arguments must be a JSON object")
        try:
            args = tool.args.model_validate(call.arguments)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'arguments'}: {e['msg']}"
                for e in exc.errors()
            )
            return self._error(call, f"invalid arguments: {problems}")

        key = (call.name, json.dumps(args.model_dump(mode="json"), sort_keys=True))
        if not tool.writes and key in self._cache:
            return ToolResult(call.id, call.name, True, self._cache[key], cached=True)
        try:
            value = tool.fn(self.ctx, args)
        except ToolError as exc:
            return self._error(call, str(exc))
        except Exception as exc:  # a broken tool must not crash the agent loop
            logger.exception("tool %s failed", call.name)
            return self._error(call, f"tool failed: {type(exc).__name__}")
        content = self._fit(dumps({"ok": True, "result": value}))
        if not tool.writes:
            self._cache[key] = content
        return ToolResult(call.id, call.name, True, content)

    def _fit(self, content: str) -> str:
        if len(content) <= self.max_result_chars:
            return content
        cut = len(content) - self.max_result_chars
        head = content[: self.max_result_chars]
        return dumps({"ok": True, "truncated": True, "omitted_chars": cut, "partial": head})

    @staticmethod
    def _error(call: ToolCall, message: str) -> ToolResult:
        return ToolResult(call.id, call.name, False, dumps({"ok": False, "error": message}))
