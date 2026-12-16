"""Rolling summaries on event time and the one-sentence video summary (§4.3, §4.8; task 4.5).

- Windows are `summary_window_s` long (15 min), aligned to the clock, in event time.
- A window with no log lines stores "No activity." without an LLM call (EC-SUM-01); a run of
  empty windows is stored as one row.
- A failed call stores the window as `summary_missing`; later windows still run (EC-SUM-02).
- Faithfulness check: an object category named in the summary but absent from the window's
  detections flags the summary (EC-SUM-03). The flag is shown, the text kept.
- The video summary is built from the stored window summaries, never raw frames, and is labelled
  partial when the run was stopped early (EC-SUM-04).
"""

import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from app.llm.model_router import ModelRouter
from app.llm.prompts import data_block
from app.llm.prompts import summarization as prompt
from app.llm.provider import LLMProvider, LLMRequest, system, user
from app.perception.parser_rules import DetectionParser
from app.property import PropertyConfig
from app.timeutil import from_db, to_db

NO_ACTIVITY = "No activity."
NO_VIDEO_ACTIVITY = "No activity was recorded."


def window_start(t: datetime, window_s: int) -> datetime:
    epoch = int(t.timestamp())
    return datetime.fromtimestamp(epoch - epoch % window_s, tz=UTC)


@dataclass
class WindowFacts:
    start: datetime
    end: datetime
    lines: list[str] = field(default_factory=list)  # "HH:MM:SS text" in property time
    categories: set[str] = field(default_factory=set)  # detected object categories

    @property
    def empty(self) -> bool:
        return not self.lines


def window_facts(
    conn: sqlite3.Connection, run_id: int, prop: PropertyConfig, start: datetime, end: datetime
) -> WindowFacts:
    facts = WindowFacts(start, end)
    rows = conn.execute(
        "SELECT t, text FROM events WHERE run_id = ? AND t >= ? AND t < ? ORDER BY t, id",
        (run_id, to_db(start), to_db(end)),
    ).fetchall()
    for r in rows:
        local = from_db(r["t"]).astimezone(prop.tz).strftime("%H:%M:%S")
        facts.lines.append(f"{local} {r['text']}")
    cats = conn.execute(
        "SELECT DISTINCT category FROM detections WHERE run_id = ? AND t >= ? AND t < ?",
        (run_id, to_db(start), to_db(end)),
    ).fetchall()
    facts.categories = {r["category"] for r in cats}
    return facts


def faithfulness_flag(text: str, facts: WindowFacts, parser: DetectionParser) -> str | None:
    """Object categories the summary names that the window never detected (EC-SUM-03)."""
    named = {d.category for d in parser.parse(text).detections if d.type != "unknown"}
    extra = sorted(named - facts.categories)
    if not extra:
        return None
    return f"mentions {', '.join(extra)} not seen in this window"


@dataclass
class SummaryText:
    status: str  # ok | summary_missing | disabled
    text: str = ""
    model: str | None = None
    error: str | None = None


class Summariser:
    """Turns window facts into text with the `summary` workload model."""

    def __init__(self, provider: LLMProvider, router: ModelRouter) -> None:
        self.provider = provider
        self.router = router

    async def window(
        self, facts: WindowFacts, prop: PropertyConfig, run_id: int | None
    ) -> SummaryText:
        start = facts.start.astimezone(prop.tz)
        end = facts.end.astimezone(prop.tz)
        # Seconds, like the log lines: a run that ends mid-window ends at its last event
        # (23:58:34), and "23:58" made the model report the log as running past the window (P9).
        body = (
            f"Window {start:%Y-%m-%d %H:%M:%S}-{end:%H:%M:%S} ({prop.timezone}) at {prop.name}.\n"
            + data_block("log", "\n".join(facts.lines))
        )
        return await self._call(prompt.WINDOW_SYSTEM, body, run_id)

    async def video(self, summaries: list[str], run_id: int | None) -> SummaryText:
        return await self._call(
            prompt.VIDEO_SYSTEM, data_block("summaries", "\n".join(summaries)), run_id
        )

    async def _call(self, instructions: str, body: str, run_id: int | None) -> SummaryText:
        inv = self.router.start("summary")
        if inv is None:
            return SummaryText("disabled")
        cfg = inv.config
        request = LLMRequest(
            model=inv.model,
            messages=[system(instructions), user(body)],
            workload="summary",
            max_output_tokens=cfg.max_output_tokens,
            temperature=cfg.temperature,
            fallback_models=(cfg.fallback_model,) if cfg.fallback_model else (),
            run_id=run_id,
        )
        try:
            response = await self.provider.complete(request)
            if response.truncated:  # cut off: one retry with twice the room (EC-AGENT-14)
                request = request.with_messages(
                    request.messages, max_output_tokens=request.max_output_tokens * 2
                )
                response = await self.provider.complete(request)
        except Exception as exc:
            return SummaryText("summary_missing", model=inv.model, error=str(exc)[:200])
        text = " ".join((response.content or "").split())
        if response.refused or response.truncated or not text:
            return SummaryText("summary_missing", model=response.model, error="empty or cut off")
        return SummaryText("ok", text, response.model)


def store_summary(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    start: datetime,
    end: datetime,
    text: str,
    kind: str = "window",
    status: str = "ok",
    flagged: str | None = None,
    model: str | None = None,
    partial: bool = False,
    source: str = "live",
) -> int:
    cur = conn.execute(
        "INSERT INTO summaries (run_id, start_t, end_t, text, kind, status, flagged, model, "
        "partial, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run_id,
            to_db(start),
            to_db(end),
            text,
            kind,
            status,
            flagged,
            model,
            int(partial),
            source,
        ),
    )
    return int(cur.lastrowid)  # type: ignore[arg-type]


def load_summaries(conn: sqlite3.Connection, run_id: int, kind: str | None = None) -> list[dict]:
    sql = "SELECT * FROM summaries WHERE run_id = ?"
    params: list = [run_id]
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    return [dict(r) for r in conn.execute(sql + " ORDER BY start_t, id", params).fetchall()]


def next_window(start: datetime, window_s: int) -> datetime:
    return start + timedelta(seconds=window_s)
