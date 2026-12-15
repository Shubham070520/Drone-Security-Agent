"""Runs the agents alongside a replay (architecture §4.5, §5.2; tasks 4.3-4.5).

The pipeline calls these hooks:
- `on_alert_opened`: a rule opened an alert. The template alert is already stored and published;
  an investigation is queued (capped per minute of event time, EC-ALERT-08). Updates of an open
  alert are not re-investigated, so an alert gets at most one decision (EC-ALERT-07).
- `on_observations`: the first sighting in a run of a type outside the property's
  `known_types` queues a novelty investigation (once per type, capped per window, EC-AGENT-15).
- `on_event_time`: closes rolling-summary windows.
- `extract`: the LLM extractor fallback for frames the lexicon parser found nothing in.

Two modes:
- **in step** (default; instant replays, tests, recordings): queued work runs after each event,
  one job at a time, so results are deterministic and tools only see the past;
- **background** (paced live replays): jobs run concurrently and are applied when they arrive;
  the replay never waits for them (EC-AGENT-16).

Decisions are applied through `AlertManager.apply_decision`, where the hard-rule guardrail lives.
Backends: `LiveBackend` calls models (and can record into a `PrecomputedStore`);
`ReplayBackend` replays a recording without any LLM call.
"""

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

from app.llm.model_router import ModelRouter
from app.memory.summaries import (
    NO_ACTIVITY,
    NO_VIDEO_ACTIVITY,
    Summariser,
    SummaryText,
    WindowFacts,
    faithfulness_flag,
    load_summaries,
    store_summary,
    window_facts,
    window_start,
)
from app.memory.tracker import Observation
from app.models import Alert, Decision, Detection, FrameEvent, RuleHit
from app.perception.parser_llm import LLMExtractor, worth_extracting
from app.perception.parser_rules import normalise
from app.reasoning.alerts import AlertChange
from app.reasoning.decision_agent import Attempt, DecisionAgent, InvestigationResult, Trigger
from app.reasoning.precomputed import PrecomputedStore
from app.reasoning.tools import RaiseAlertArgs, ToolContext, existing_frame_ids, raise_alert
from app.storage.decisions import finish_decision, set_outcome, start_decision
from app.timeutil import from_db, to_db

if TYPE_CHECKING:
    from app.pipeline import Pipeline

logger = logging.getLogger(__name__)


# -- backends ----------------------------------------------------------------------------


class Backend(Protocol):
    decisions_enabled: bool
    extraction_enabled: bool
    summaries_enabled: bool
    source: str

    async def investigate(self, trigger: Trigger, ctx: ToolContext) -> InvestigationResult: ...
    async def extract(self, description: str, run_id: int) -> tuple[list[Detection], dict]: ...
    async def window(self, facts: WindowFacts, ctx: ToolContext) -> SummaryText: ...
    async def video(self, texts: list[str], ctx: ToolContext) -> SummaryText: ...
    async def aclose(self) -> None: ...


class LiveBackend:
    source = "live"

    def __init__(
        self,
        router: ModelRouter,
        decision: DecisionAgent | None,
        extractor: LLMExtractor | None,
        summariser: Summariser | None,
        *,
        close: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.router = router
        self.decision = decision
        self.extractor = extractor
        self.summariser = summariser
        self._close = close
        enabled = router.registry.enabled  # a workload with no usable model stays off
        self.decisions_enabled = decision is not None and enabled("decision")
        self.extraction_enabled = extractor is not None and enabled("extraction")
        self.summaries_enabled = summariser is not None and enabled("summary")

    async def investigate(self, trigger: Trigger, ctx: ToolContext) -> InvestigationResult:
        assert self.decision is not None
        return await self.decision.investigate(trigger, ctx)

    async def extract(self, description: str, run_id: int) -> tuple[list[Detection], dict]:
        assert self.extractor is not None
        return await self.extractor.extract(description, run_id=run_id)

    async def window(self, facts: WindowFacts, ctx: ToolContext) -> SummaryText:
        assert self.summariser is not None
        return await self.summariser.window(facts, ctx.prop, ctx.run_id)

    async def video(self, texts: list[str], ctx: ToolContext) -> SummaryText:
        assert self.summariser is not None
        return await self.summariser.video(texts, ctx.run_id)

    async def aclose(self) -> None:
        if self._close is not None:
            await self._close()


class ReplayBackend:
    """Replays a `PrecomputedStore`: no model is called."""

    source = "precomputed"
    decisions_enabled = extraction_enabled = summaries_enabled = True

    def __init__(self, store: PrecomputedStore) -> None:
        self.store = store

    async def investigate(self, trigger: Trigger, ctx: ToolContext) -> InvestigationResult:
        rec = self.store.decisions.get(trigger.key)
        if rec is None:  # EC-PRE-02
            did = start_decision(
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
                source=self.source,
                status="no_recording",
            )
            return InvestigationResult(
                [Attempt(did, None, "no_recording", error="no recorded decision for this trigger")]
            )
        attempts: list[Attempt] = []
        parent: int | None = None
        for a in rec["attempts"]:
            did = start_decision(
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
                model=a.get("model"),
                parent_id=parent,
                escalation_reason=a.get("escalation_reason"),
                prompt_version=self.store.stamp["prompts"].get("decision"),
                source=self.source,
            )
            decision = Decision.model_validate(a["decision"]) if a.get("decision") else None
            finish_decision(
                ctx.conn,
                did,
                status=a["status"],
                tool_trace=a.get("trace"),
                output=a.get("decision"),
                usage=a.get("usage"),
                error=a.get("error"),
            )
            attempts.append(
                Attempt(
                    did,
                    a.get("model"),
                    a["status"],
                    a.get("escalation_reason"),
                    decision,
                    a.get("trace") or [],
                    a.get("usage") or [],
                    a.get("error"),
                )
            )
            parent = did
        self._replay_effects(rec, attempts, trigger, ctx)
        return InvestigationResult(attempts)

    @staticmethod
    def _replay_effects(
        rec: dict, attempts: list[Attempt], trigger: Trigger, ctx: ToolContext
    ) -> None:
        """Re-apply successful raise_alert calls. Alert IDs differ between databases: the
        recorded trigger alert maps to this run's trigger alert; other IDs are skipped."""
        for attempt in attempts:
            for call in attempt.trace:
                if call.get("tool") != "raise_alert" or not call.get("ok"):
                    continue
                args = dict(call.get("arguments") or {})
                related = args.get("related_alert_id")
                if related is not None:
                    if related != rec.get("trigger_alert_id") or trigger.alert_id is None:
                        continue
                    args["related_alert_id"] = trigger.alert_id
                try:
                    raise_alert(ctx, RaiseAlertArgs.model_validate(args))
                except Exception as exc:  # a recording that no longer applies is skipped
                    logger.warning("skipping recorded raise_alert: %s", exc)

    async def extract(self, description: str, run_id: int) -> tuple[list[Detection], dict]:
        rec = self.store.extractions.get(extraction_key(description))
        if rec is None:
            return [], {"status": "no_recording"}
        return [Detection.model_validate(d) for d in rec["detections"]], rec.get("info", {})

    async def window(self, facts: WindowFacts, ctx: ToolContext) -> SummaryText:
        rec = self.store.summaries.get(to_db(facts.start))
        if rec is None:
            return SummaryText("summary_missing", error="no recorded summary")
        return SummaryText(rec["status"], rec.get("text", ""), rec.get("model"), rec.get("error"))

    async def video(self, texts: list[str], ctx: ToolContext) -> SummaryText:
        rec = self.store.video
        if rec is None:
            return SummaryText("summary_missing", error="no recorded summary")
        return SummaryText(rec["status"], rec.get("text", ""), rec.get("model"), rec.get("error"))

    async def aclose(self) -> None:
        return None


def extraction_key(description: str) -> str:
    return " ".join(normalise(description).split())


# -- runner ------------------------------------------------------------------------------


@dataclass
class RunnerConfig:
    summary_window_s: int = 900
    decision_triggers_per_min: int = 6
    novelty_triggers_per_window: int = 3
    concurrency: int = 2
    background: bool = False


@dataclass
class _RunState:
    trigger_times: deque = field(default_factory=deque)
    novel_seen: set[str] = field(default_factory=set)
    novelty_count: dict[datetime, int] = field(default_factory=dict)
    window: datetime | None = None  # start of the open summary window
    empty_since: datetime | None = None  # a run of empty windows not yet stored
    empty_until: datetime | None = None
    last_t: datetime | None = None
    extract_cache: dict[str, list[Detection]] = field(default_factory=dict)


class AgentRunner:
    def __init__(
        self,
        backend: Backend,
        config: RunnerConfig | None = None,
        *,
        record: PrecomputedStore | None = None,
    ) -> None:
        self.backend = backend
        self.config = config or RunnerConfig()
        self.record = record
        self.p: Pipeline | None = None
        self.s = _RunState()
        self._queue: list[tuple[str, Callable[[], Awaitable[None]]]] = []
        self._tasks: set[asyncio.Task] = set()
        self._sem = asyncio.Semaphore(self.config.concurrency)
        self.errors: list[str] = []

    # -- setup -------------------------------------------------------------------------

    def attach(self, pipeline: "Pipeline") -> None:
        self.p = pipeline
        self.s = _RunState()

    @property
    def pipeline(self) -> "Pipeline":
        if self.p is None:
            raise RuntimeError("AgentRunner is not attached to a pipeline")
        return self.p

    def context(self, now: datetime, opened: list[int] | None = None) -> ToolContext:
        p = self.pipeline

        def on_change(change: AlertChange) -> None:
            if opened is not None and change.kind == "opened":
                opened.append(change.alert.alert_id)  # type: ignore[arg-type]
            p.agent_change(change)

        return ToolContext(
            conn=p.conn,
            run_id=p.run_id,
            prop=p.prop,
            lexicon=p.parser.lexicon,
            now=now,
            engine=p.engine,
            dwell=p.dwell,
            tracker=p.tracker,
            alerts=p.alerts,
            on_change=on_change,
        )

    # -- hooks from the pipeline (synchronous) ------------------------------------------

    def on_alert_opened(self, alert: Alert, hit: RuleHit) -> None:
        if not self.backend.decisions_enabled:
            return
        trigger = Trigger(
            kind="rule",
            t=hit.t,
            alert_id=alert.alert_id,
            rule_id=hit.rule_id,
            hard=hit.hard,
            severity=hit.severity,
            message=alert.message,
            entity_id=hit.entity_id,
            zone=hit.zone,
            drone_id=hit.drone_id,
            evidence_frame_ids=hit.evidence_frame_ids,
        )
        times = self.s.trigger_times
        while times and (hit.t - times[0]).total_seconds() >= 60:
            times.popleft()
        if len(times) >= self.config.decision_triggers_per_min:  # EC-ALERT-08
            self._skip(trigger, f"over {self.config.decision_triggers_per_min} investigations/min")
            return
        times.append(hit.t)
        self._submit(trigger.key, lambda: self._investigate(trigger))

    def on_observations(self, observations: list[Observation], zone: str, t: datetime) -> None:
        if not self.backend.decisions_enabled:
            return
        prop = self.pipeline.prop
        for obs in observations:
            type_ = obs.detection.type
            if prop.is_known_type(type_) or type_ in self.s.novel_seen:
                continue
            self.s.novel_seen.add(type_)  # each novel type once per run (EC-AGENT-15)
            trigger = Trigger(
                kind="novelty",
                t=t,
                entity_id=obs.entity.entity_id,
                zone=zone,
                frame_id=obs.frame_id,
                evidence_frame_ids=(obs.frame_id,),
                object_type=type_,
                object_label=obs.detection.label(),
            )
            win = window_start(t, self.config.summary_window_s)
            count = self.s.novelty_count.get(win, 0)
            if count >= self.config.novelty_triggers_per_window:
                self._skip(trigger, "novelty cap for this window")
                continue
            self.s.novelty_count[win] = count + 1
            self._submit(trigger.key, lambda tr=trigger: self._investigate(tr))

    def on_event_time(self, t: datetime) -> None:
        self.s.last_t = t if self.s.last_t is None else max(self.s.last_t, t)
        if not self.backend.summaries_enabled:
            return
        size = self.config.summary_window_s
        if self.s.window is None:
            self.s.window = window_start(t, size)
            return
        current = window_start(t, size)
        if current <= self.s.window:
            return
        # Close every window before `current`. Windows with no events are merged into one row.
        start = self.s.window
        while start < current:
            end = start + timedelta(seconds=size)
            self._close_window(start, end)
            start = end
        self.s.window = current

    async def extract(self, frame: FrameEvent) -> list[Detection]:
        if not self.backend.extraction_enabled or not worth_extracting(frame.description):
            return []
        key = extraction_key(frame.description)
        if key in self.s.extract_cache:
            return self.s.extract_cache[key]
        try:
            detections, info = await self.backend.extract(frame.description, self.pipeline.run_id)
        except Exception as exc:  # never let the fallback parser stop the pipeline
            logger.exception("extractor failed")
            detections, info = [], {"status": "error", "error": type(exc).__name__}
        self.s.extract_cache[key] = detections
        if self.record is not None:
            self.record.extractions[key] = {
                "detections": [d.model_dump(mode="json") for d in detections],
                "info": info,
            }
        self.pipeline.publish(
            "extraction",
            {
                "frame_id": frame.frame_id,
                "objects": [d.label() for d in detections],
                **{k: v for k, v in info.items() if k in ("status", "model", "dropped", "error")},
            },
        )
        return detections

    # -- scheduling ----------------------------------------------------------------------

    def _submit(self, name: str, job: Callable[[], Awaitable[None]]) -> None:
        if self.config.background:
            task = asyncio.get_running_loop().create_task(self._guard(name, job))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        else:
            self._queue.append((name, job))

    async def _guard(self, name: str, job: Callable[[], Awaitable[None]]) -> None:
        async with self._sem:
            try:
                await job()
            except Exception as exc:  # an agent failure must never break the replay
                logger.exception("agent job %s failed", name)
                self.errors.append(f"{name}: {type(exc).__name__}: {exc}")

    async def settle(self) -> None:
        """In-step mode: run everything queued so far, in order."""
        while self._queue:
            name, job = self._queue.pop(0)
            await self._guard(name, job)

    async def drain(self) -> None:
        await self.settle()
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
        await self.settle()

    def cancel(self) -> None:
        self._queue.clear()
        for task in list(self._tasks):
            task.cancel()

    async def finish(self, status: str) -> None:
        """End of run: wait for pending work, close the last window, write the video summary."""
        await self.drain()
        if self.backend.summaries_enabled and self.s.window is not None and self.s.last_t:
            end = min(
                self.s.window + timedelta(seconds=self.config.summary_window_s),
                self.s.last_t + timedelta(seconds=1),
            )
            self._close_window(self.s.window, end)
            self._flush_empty()
            await self.drain()
            await self._video_summary(partial=status != "completed")
            await self.drain()

    async def aclose(self) -> None:
        self.cancel()
        await self.backend.aclose()

    # -- investigations ------------------------------------------------------------------

    async def _investigate(self, trigger: Trigger) -> None:
        opened: list[int] = []
        ctx = self.context(trigger.t, opened)
        result = await self.backend.investigate(trigger, ctx)
        self._apply(trigger, result, ctx, opened)
        if self.record is not None and self.backend.source == "live":
            self.record.decisions[trigger.key] = {
                "trigger_alert_id": trigger.alert_id,
                "attempts": [_attempt_json(a) for a in result.attempts],
            }

    def _apply(
        self, trigger: Trigger, result: InvestigationResult, ctx: ToolContext, opened: list[int]
    ) -> None:
        p = self.pipeline
        final = result.final
        decision = result.decision
        did = final.decision_id
        outcome, note, alert_id = "template_kept", final.error or final.status, trigger.alert_id
        if decision is not None:
            # EC-AGENT-12: unknown evidence dropped; if none remain, the trigger's own frames.
            evidence = existing_frame_ids(ctx, decision.evidence_frame_ids) or list(
                trigger.evidence_frame_ids
            )
            decision = decision.model_copy(update={"evidence_frame_ids": evidence})
            if trigger.alert_id is not None:
                r = p.alerts.apply_decision(trigger.alert_id, decision)
                outcome, note = r.outcome, r.note
                if r.alert is not None:
                    p.agent_change(AlertChange("decision", r.alert, r.note))
            elif decision.action in ("raise", "update_existing"):
                if opened:  # raise_alert already opened one: add the analysis to it
                    alert_id = opened[0]
                    r = p.alerts.apply_decision(alert_id, decision)
                    outcome, note = r.outcome, r.note
                    if r.alert is not None:
                        p.agent_change(AlertChange("decision", r.alert, r.note))
                else:
                    change = p.alerts.open_agent_alert(
                        t=trigger.t,
                        severity=decision.severity,
                        message=decision.message,
                        rationale=decision.rationale,
                        recommendation=decision.recommendation,
                        zone=trigger.zone,
                        entity_id=trigger.entity_id,
                        evidence_frame_ids=evidence,
                    )
                    alert_id = change.alert.alert_id
                    outcome, note = "opened", None
                    p.agent_change(change)
            else:
                outcome, note = "no_alert", decision.rationale
        if did is not None:
            set_outcome(p.conn, did, outcome, note, alert_id)
        p.publish(
            "decision",
            {
                "decision_id": did,
                "trigger": trigger.kind,
                "trigger_key": trigger.key,
                "alert_id": alert_id,
                "status": final.status,
                "outcome": outcome,
                "model": final.model,
                "escalated": len(result.attempts) > 1 or bool(final.escalation_reason),
                "decision": decision.model_dump(mode="json") if decision else None,
            },
        )

    def _skip(self, trigger: Trigger, reason: str) -> None:
        p = self.pipeline
        did = start_decision(
            p.conn,
            p.run_id,
            t=trigger.t,
            trigger=trigger.kind,
            workload="decision",
            trigger_key=trigger.key,
            alert_id=trigger.alert_id,
            rule_id=trigger.rule_id,
            entity_id=trigger.entity_id,
            zone=trigger.zone,
            source=self.backend.source,
            status="skipped_cap",
        )
        set_outcome(p.conn, did, "template_kept", reason)
        p.publish("decision", {"decision_id": did, "status": "skipped_cap", "note": reason})

    # -- summaries -----------------------------------------------------------------------

    def _close_window(self, start: datetime, end: datetime) -> None:
        p = self.pipeline
        facts = window_facts(p.conn, p.run_id, p.prop, start, end)
        if facts.empty:  # EC-SUM-01: no LLM call; consecutive empty windows become one row
            if self.s.empty_since is None:
                self.s.empty_since = start
            self.s.empty_until = end
            return
        self._flush_empty()
        self._submit(f"summary {to_db(start)}", lambda: self._summarise(facts))

    def _flush_empty(self) -> None:
        if self.s.empty_since is None or self.s.empty_until is None:
            return
        p = self.pipeline
        store_summary(
            p.conn,
            p.run_id,
            start=self.s.empty_since,
            end=self.s.empty_until,
            text=NO_ACTIVITY,
            status="empty",
            source=self.backend.source,
        )
        self.s.empty_since = None
        self.s.empty_until = None

    async def _summarise(self, facts: WindowFacts) -> None:
        p = self.pipeline
        ctx = self.context(facts.end)
        text = await self.backend.window(facts, ctx)
        flagged = faithfulness_flag(text.text, facts, p.parser) if text.status == "ok" else None
        store_summary(
            p.conn,
            p.run_id,
            start=facts.start,
            end=facts.end,
            text=text.text,
            status=text.status,
            flagged=flagged,
            model=text.model,
            source=self.backend.source,
        )
        if self.record is not None and self.backend.source == "live":
            self.record.summaries[to_db(facts.start)] = _summary_json(text)
        p.publish(
            "summary",
            {
                "kind": "window",
                "start": to_db(facts.start),
                "end": to_db(facts.end),
                "status": text.status,
                "text": text.text,
                "flagged": flagged,
            },
        )

    async def _video_summary(self, partial: bool) -> None:
        p = self.pipeline
        rows = load_summaries(p.conn, p.run_id, "window")
        if not rows:
            return
        texts = [
            f"{from_db(r['start_t']).astimezone(p.prop.tz):%H:%M}: {r['text']}"
            for r in rows
            if r["status"] == "ok" and r["text"]
        ]
        start, end = from_db(rows[0]["start_t"]), from_db(rows[-1]["end_t"])
        if not texts:
            missing = any(r["status"] == "summary_missing" for r in rows)
            text = SummaryText(
                "summary_missing" if missing else "ok", "" if missing else NO_VIDEO_ACTIVITY
            )
        else:
            text = await self.backend.video(texts, self.context(end))
            if self.record is not None and self.backend.source == "live":
                self.record.video = _summary_json(text)
        store_summary(
            p.conn,
            p.run_id,
            start=start,
            end=end,
            text=text.text,
            kind="video",
            status=text.status,
            model=text.model,
            partial=partial,
            source=self.backend.source,
        )
        p.publish(
            "summary",
            {"kind": "video", "status": text.status, "text": text.text, "partial": partial},
        )


def _attempt_json(a: Attempt) -> dict[str, Any]:
    return {
        "model": a.model,
        "status": a.status,
        "escalation_reason": a.escalation_reason,
        "decision": a.decision.model_dump(mode="json") if a.decision else None,
        "trace": a.trace,
        "usage": a.usage,
        "error": a.error,
    }


def _summary_json(text: SummaryText) -> dict[str, Any]:
    return {"status": text.status, "text": text.text, "model": text.model, "error": text.error}
