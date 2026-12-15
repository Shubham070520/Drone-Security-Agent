"""Decision agent (architecture §4.5, task 4.2).

Runs only on triggers: a rule hit that opened an alert, or the first sighting of an object type
this property doesn't usually see (novelty). Each investigation:
1. picks and pins a model (`ModelRouter.start`); a hard CRITICAL hit goes straight to the
   escalation model (§7.4),
2. runs the bounded tool loop (`run_tool_loop`) with the decision allow-list,
3. returns a validated `Decision`, or a failure status. It never applies anything itself: the
   `AgentRunner` applies the decision through the alert manager, where the guardrail lives.
If the cheaper model's answer is invalid twice or it hits the round cap, a *new* investigation
starts on the escalation model (EC-ROUTE-03/04).
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from app.llm.agent_loop import run_tool_loop
from app.llm.model_router import Investigation, ModelRouter
from app.llm.prompts import data_block
from app.llm.prompts import decision_agent as prompt
from app.llm.provider import LLMProvider, LLMRequest, system, user
from app.llm.response_validator import strict_schema_for
from app.llm.tool_executor import ToolExecutor
from app.models import Decision, Severity
from app.reasoning.tools import ToolContext
from app.storage.decisions import finish_decision, start_decision
from app.timeutil import to_db

DECISION_SCHEMA = strict_schema_for(Decision)


@dataclass(frozen=True)
class Trigger:
    kind: Literal["rule", "novelty"]
    t: datetime
    alert_id: int | None = None
    rule_id: str | None = None
    hard: bool = False
    severity: Severity | None = None
    message: str = ""  # the template alert's message
    entity_id: str | None = None
    zone: str | None = None
    drone_id: str | None = None
    frame_id: int | None = None
    evidence_frame_ids: tuple[int, ...] = ()
    object_type: str | None = None  # novelty
    object_label: str | None = None

    @property
    def key(self) -> str:
        """Stable across replays of the same scenario (alert IDs are not): used to match
        pre-computed decisions to triggers."""
        if self.kind == "rule":
            parts = [self.rule_id, self.entity_id, self.zone, self.drone_id]
        else:
            parts = [self.object_type, self.entity_id, self.zone]
        return "|".join([self.kind, *(p or "-" for p in parts), to_db(self.t)])


@dataclass
class Attempt:
    """One investigation on one model (an escalation is a second attempt)."""

    decision_id: int | None
    model: str | None
    status: str
    escalation_reason: str | None = None
    decision: Decision | None = None
    trace: list[dict] = field(default_factory=list)
    usage: list[dict] = field(default_factory=list)
    error: str | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class InvestigationResult:
    attempts: list[Attempt]

    @property
    def final(self) -> Attempt:
        return self.attempts[-1]

    @property
    def decision(self) -> Decision | None:
        return self.final.decision if self.final.status == "ok" else None


class DecisionAgent:
    def __init__(self, provider: LLMProvider, router: ModelRouter, *, max_rounds: int = 4) -> None:
        self.provider = provider
        self.router = router
        self.max_rounds = max_rounds

    async def investigate(self, trigger: Trigger, ctx: ToolContext) -> InvestigationResult:
        inv = self.router.start("decision")
        if inv is None:
            return InvestigationResult([Attempt(None, None, "disabled")])
        if trigger.hard and trigger.severity == Severity.CRITICAL:
            inv = self.router.escalate(inv, "hard_critical") or inv
        first = await self._attempt(inv, trigger, ctx, parent_id=None)
        attempts = [first]
        if first.status in ("invalid_output", "round_cap") and not inv.escalated:
            reason = "validation_failed" if first.status == "invalid_output" else "round_cap"
            stronger = self.router.escalate(inv, reason)
            if stronger is not None:  # EC-ROUTE-03: no escalation model -> keep the template
                attempts.append(
                    await self._attempt(stronger, trigger, ctx, parent_id=first.decision_id)
                )
        return InvestigationResult(attempts)

    async def _attempt(
        self, inv: Investigation, trigger: Trigger, ctx: ToolContext, parent_id: int | None
    ) -> Attempt:
        decision_id = start_decision(
            ctx.conn,
            ctx.run_id,
            t=trigger.t,
            trigger=trigger.kind,
            workload="decision",
            trigger_key=trigger.key,
            alert_id=trigger.alert_id,
            rule_id=trigger.rule_id,
            entity_id=trigger.entity_id,
            zone=trigger.zone,
            model=inv.model,
            parent_id=parent_id,
            escalation_reason=inv.escalation_reason,
            prompt_version=prompt.VERSION,
        )
        executor = ToolExecutor(ctx, "decision")
        cfg = inv.config
        request = LLMRequest(
            model=inv.model,
            messages=build_messages(trigger, ctx, self.max_rounds),
            workload="decision",
            tools=executor.specs(),
            response_schema=DECISION_SCHEMA,
            max_output_tokens=cfg.max_output_tokens,
            temperature=cfg.temperature,
            run_id=ctx.run_id,
            decision_id=decision_id,
        )
        out = await run_tool_loop(
            self.provider,
            self.router,
            inv,
            request,
            executor,
            Decision,
            max_rounds=self.max_rounds,
            last_round_note=prompt.LAST_ROUND_NOTE,
        )
        finish_decision(
            ctx.conn,
            decision_id,
            status=out.status,
            model=out.model,
            tool_trace=out.trace,
            output=out.value.model_dump(mode="json") if out.value else None,
            usage=out.usage,
            error="; ".join(filter(None, [*out.notes, out.error])) or None,
        )
        return Attempt(
            decision_id=decision_id,
            model=out.model,
            status=out.status,
            escalation_reason=inv.escalation_reason,
            decision=out.value,
            trace=out.trace,
            usage=out.usage,
            error=out.error,
            notes=out.notes,
        )


def build_messages(trigger: Trigger, ctx: ToolContext, max_rounds: int) -> list[dict]:
    """Stable first (instructions + property), volatile last (the trigger and its frame)."""
    stable = prompt.system_prompt(max_rounds) + "\n\n" + prompt.property_context(ctx.prop)
    return [system(stable), user(trigger_text(trigger, ctx))]


def open_alerts_for(ctx: ToolContext, entity_id: str | None) -> list[dict]:
    """Alerts not yet resolved for one entity in this run (v2 shows them on novelty triggers)."""
    if not entity_id:
        return []
    rows = ctx.conn.execute(
        "SELECT alert_id, rule_id, message FROM alerts "
        "WHERE run_id = ? AND entity_id = ? AND status != 'resolved' ORDER BY alert_id",
        (ctx.run_id, entity_id),
    ).fetchall()
    return [dict(r) for r in rows]


def trigger_text(trigger: Trigger, ctx: ToolContext) -> str:
    lines: list[str] = []
    if trigger.kind == "rule":
        rule = ctx.engine.rules.get(trigger.rule_id) if ctx.engine and trigger.rule_id else None
        kind = "hard" if trigger.hard else "soft"
        severity = trigger.severity.value if trigger.severity else "?"
        lines.append(
            f"Trigger: rule {trigger.rule_id} ({kind}, {severity}) opened alert "
            f"#{trigger.alert_id}: {trigger.message!r}"
        )
        if rule is not None:
            lines.append(f"Rule meaning: {rule.description}.")
    else:
        lines.append(
            prompt.novelty_line(
                trigger.object_label, trigger.object_type, open_alerts_for(ctx, trigger.entity_id)
            )
        )
    where = []
    if trigger.entity_id:
        entity = ctx.entity(trigger.entity_id)
        where.append(f"entity {trigger.entity_id}" + (f" ({entity.label})" if entity else ""))
    if trigger.zone:
        where.append(f"zone {trigger.zone} ({ctx.prop.zone_name(trigger.zone)})")
    if trigger.drone_id:
        where.append(f"drone {trigger.drone_id}")
    if where:
        lines.append("Involves: " + ", ".join(where) + ".")
    lines.append(f"Event time: {ctx.local(trigger.t)}.")
    frame_id = trigger.frame_id or (
        trigger.evidence_frame_ids[-1] if trigger.evidence_frame_ids else None
    )
    if frame_id is not None:
        row = ctx.conn.execute(
            "SELECT description FROM frames WHERE run_id = ? AND frame_id = ?",
            (ctx.run_id, frame_id),
        ).fetchone()
        if row is not None:
            lines.append(f"Latest frame {frame_id}:")
            lines.append(data_block("frame", row["description"]))
    lines.append("Investigate as needed, then give your final JSON answer.")
    return "\n".join(lines)
