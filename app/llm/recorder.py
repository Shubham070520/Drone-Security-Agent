"""One `llm_calls` row per OpenRouter request, success or failure (architecture §7.5, task 3.9).

`RecordingProvider` wraps any provider; invariant I6 (exactly one row per request) holds because
the row is written in `finally`-style on both paths. Errors are stored by kind and message only,
which never contain the API key (I5).
"""

import sqlite3
import time
from datetime import UTC, datetime

from app.llm.client import LLMError
from app.llm.provider import LLMProvider, LLMRequest, LLMResponse
from app.timeutil import to_db


def record_call(
    conn: sqlite3.Connection,
    request: LLMRequest,
    response: LLMResponse | None = None,
    error: LLMError | Exception | None = None,
    latency_ms: int | None = None,
) -> int:
    if response is not None:
        status = "ok"
        values = (
            response.model or request.model,
            response.provider,
            response.generation_id,
            response.input_tokens,
            response.output_tokens,
            response.cached_tokens,
            response.cost,
            response.latency_ms if latency_ms is None else latency_ms,
            response.finish_reason,
            None,
        )
    else:
        status = getattr(error, "kind", "error")
        message = getattr(error, "message", None) or type(error).__name__
        values = (
            request.model,
            None,
            None,
            None,
            None,
            None,
            None,
            getattr(error, "latency_ms", None) if latency_ms is None else latency_ms,
            None,
            message[:500],
        )
    cur = conn.execute(
        "INSERT INTO llm_calls (run_id, decision_id, t, workload, model, provider, generation_id, "
        "input_tokens, output_tokens, cached_tokens, cost_usd, latency_ms, finish_reason, error, "
        "status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            request.run_id,
            request.decision_id,
            to_db(datetime.now(UTC)),  # audit time (wall clock), not event time
            request.workload,
            *values,
            status,
        ),
    )
    return int(cur.lastrowid)  # type: ignore[arg-type]


class RecordingProvider:
    def __init__(self, inner: LLMProvider, conn: sqlite3.Connection) -> None:
        self.inner = inner
        self.conn = conn

    async def complete(self, request: LLMRequest) -> LLMResponse:
        started = time.perf_counter()
        try:
            response = await self.inner.complete(request)
        except Exception as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            record_call(self.conn, request, error=exc, latency_ms=elapsed)
            raise
        record_call(self.conn, request, response=response)
        return response
