"""Q&A agent (architecture §4.8, task 4.7).

Answers questions about one run with the same tools as the decision agent, but read-only
(`raise_alert` is not on its allow-list, EC-INJ-04). Answers cite frame IDs; IDs that don't exist
in the run are stripped before returning (EC-QA-04). No run, or no Q&A model -> an answer without
any LLM call (EC-QA-05, EC-ROUTE-01).
"""

import sqlite3
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from app.llm.agent_loop import run_tool_loop
from app.llm.model_router import ModelRouter
from app.llm.prompts import data_block
from app.llm.prompts import qa as prompt
from app.llm.provider import LLMProvider, LLMRequest, system, user
from app.llm.tool_executor import ToolExecutor
from app.perception.parser_rules import Lexicon
from app.property import PropertyConfig
from app.reasoning.tools import ToolContext, existing_frame_ids
from app.storage.decisions import finish_decision, start_decision
from app.timeutil import from_db

MAX_QUESTION_CHARS = 2000


class QAAnswer(BaseModel):
    answer: str = Field(min_length=1, max_length=2000)
    frame_ids: list[int] = Field(default_factory=list, max_length=50)


@dataclass
class Citation:
    frame_id: int
    time: str
    zone: str
    description: str


@dataclass
class QAResult:
    answer: str
    status: str  # ok | no_data | disabled | <loop failure status>
    citations: list[Citation] = field(default_factory=list)
    decision_id: int | None = None
    model: str | None = None


class QAAgent:
    def __init__(
        self, provider: LLMProvider | None, router: ModelRouter | None, *, max_rounds: int = 4
    ) -> None:
        self.provider = provider
        self.router = router
        self.max_rounds = max_rounds

    async def ask(
        self,
        conn: sqlite3.Connection,
        run_id: int,
        question: str,
        prop: PropertyConfig,
        lexicon: Lexicon,
    ) -> QAResult:
        question = question.strip()[:MAX_QUESTION_CHARS]
        run = conn.execute(
            "SELECT run_id, scenario_id, first_event_t, last_event_t FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        last = conn.execute("SELECT MAX(t) AS t FROM frames WHERE run_id = ?", (run_id,)).fetchone()
        if run is None or last is None or last["t"] is None:
            return QAResult("There is no recorded data for this run yet.", "no_data")
        inv = self.router.start("qa") if self.router else None
        if inv is None or self.provider is None:
            return QAResult("Q&A is not available: no model is configured for it.", "disabled")

        first = conn.execute(
            "SELECT MIN(t) AS t FROM frames WHERE run_id = ?", (run_id,)
        ).fetchone()
        start_t, end_t = from_db(first["t"]), from_db(last["t"])
        ctx = ToolContext(conn=conn, run_id=run_id, prop=prop, lexicon=lexicon, now=end_t)
        decision_id = start_decision(
            conn,
            run_id,
            t=end_t,
            trigger="question",
            workload="qa",
            model=inv.model,
            prompt_version=prompt.VERSION,
            question=question,
        )
        executor = ToolExecutor(ctx, "qa")
        context = (
            f"Run {run_id} (scenario {run['scenario_id']}) at {prop.name} covers "
            f"{ctx.local(start_t)} to {ctx.local(end_t)} ({prop.timezone})."
        )
        request = LLMRequest(
            model=inv.model,
            messages=[
                system(prompt.system_prompt(self.max_rounds)),
                user(context + "\nQuestion:\n" + data_block("question", question)),
            ],
            workload="qa",
            tools=executor.specs(),
            max_output_tokens=inv.config.max_output_tokens,
            temperature=inv.config.temperature,
            run_id=run_id,
            decision_id=decision_id,
        )
        out = await run_tool_loop(
            self.provider, self.router, inv, request, executor, QAAnswer, max_rounds=self.max_rounds
        )
        citations: list[Citation] = []
        if out.value is not None:
            kept = existing_frame_ids(ctx, out.value.frame_ids)  # EC-QA-04
            citations = _citations(ctx, kept)
            out.value = out.value.model_copy(update={"frame_ids": kept})
        finish_decision(
            conn,
            decision_id,
            status=out.status,
            model=out.model,
            tool_trace=out.trace,
            output=out.value.model_dump(mode="json") if out.value else None,
            usage=out.usage,
            error=out.error,
        )
        if out.value is None:
            return QAResult(
                "Sorry, I couldn't answer that just now. Please try again.",
                out.status,
                decision_id=decision_id,
                model=out.model,
            )
        return QAResult(out.value.answer, "ok", citations, decision_id, out.model)


def _citations(ctx: ToolContext, frame_ids: list[int]) -> list[Citation]:
    if not frame_ids:
        return []
    marks = ",".join("?" * len(frame_ids))
    rows = ctx.conn.execute(
        f"SELECT frame_id, t, zone, description FROM frames WHERE run_id = ? "
        f"AND frame_id IN ({marks})",
        (ctx.run_id, *frame_ids),
    ).fetchall()
    by_id = {r["frame_id"]: r for r in rows}
    return [
        Citation(f, ctx.local(from_db(by_id[f]["t"])), by_id[f]["zone"], by_id[f]["description"])
        for f in frame_ids
        if f in by_id
    ]
