"""Pipeline: ingest -> sync -> zones -> parser -> memory -> rules -> alerts -> storage (§3).

Per frame:  zone -> detections -> entity tracker -> dwell timers -> log lines -> rule engine
            -> alert manager -> (decision hook) -> persist memory.
Per telemetry sample: drone-safety rules, latched alerts resolve when readings recover, and a
telemetry-gap alert resolves when telemetry resumes.

Everything here is deterministic. Phase 4 adds the agents through an optional `AgentRunner`
(`agents=`): it is told about opened alerts, novel object types and event time, and supplies the
LLM extractor fallback. Template alerts are stored and published before any agent runs, so no
LLM outcome can delay or hide them (§4.5).
"""

import asyncio
import bisect
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from app.clips import clip_url
from app.ingest.bus import EventBus
from app.ingest.clock import ReplayController, ReplayStatus
from app.ingest.scenario_loader import Scenario
from app.memory import state
from app.memory.dwell import DwellTimer, DwellTracker
from app.memory.tracker import EntityTracker
from app.models import Alert, AlertStatus, RuleHit, TelemetryEvent
from app.perception.parser_rules import DetectionParser, Lexicon, ParseResult
from app.perception.sync import SyncedFrame, Synchroniser, SyncOutput
from app.perception.zones import ZoneResolver
from app.property import PropertyConfig
from app.reasoning.alerts import AlertChange, AlertManager, load_alerts
from app.reasoning.rules import DEFAULT_MIN_CONFIDENCE, Rule, RuleEngine, load_rules
from app.storage import db
from app.storage.events import alert_line, detection_line, insert_event, resolved_line
from app.timeutil import from_db, to_db

if TYPE_CHECKING:
    from app.reasoning.agent_runner import AgentRunner

COMMIT_EVERY = 200

# Called for every opened/updated alert with the hit that caused it (Phase 4: decision agent).
DecisionHook = Callable[[AlertChange, RuleHit, "Pipeline"], None]


@dataclass
class RunResult:
    run_id: int
    status: str
    frames: int = 0
    telemetry: int = 0
    detections: int = 0
    rejected: int = 0
    log: list[str] = field(default_factory=list)
    alerts: list[Alert] = field(default_factory=list)


class Pipeline:
    def __init__(
        self,
        conn: sqlite3.Connection,
        run_id: int,
        prop: PropertyConfig,
        lexicon: Lexicon,
        rules: list[Rule],
        *,
        bus: EventBus | None = None,
        decision_hook: DecisionHook | None = None,
        agents: "AgentRunner | None" = None,
        resume: bool = False,
    ) -> None:
        self.conn = conn
        self.run_id = run_id
        self.prop = prop
        self.bus = bus
        self.decision_hook = decision_hook
        self.agents = agents
        self.result: RunResult | None = None  # the run being filled (agent changes log into it)
        self.zones = ZoneResolver(prop.zones)
        self.parser = DetectionParser(lexicon, zone_aliases=prop.zone_aliases())
        self.engine = RuleEngine(rules, prop)
        th = prop.thresholds
        # Resuming reloads working memory from the database (EC-ENT-11).
        self.tracker = EntityTracker(prop, state.load_entities(conn, run_id) if resume else None)
        self.dwell = DwellTracker(
            th.max_gap_s, th.max_unobserved_s, state.load_dwell(conn, run_id) if resume else None
        )
        self.alerts = AlertManager(
            conn, run_id, self.engine.rules, load_alerts(conn, run_id) if resume else None
        )
        # Per drone: telemetry times (for the gap rule) and first event time (EC-IN-16).
        self._tel_times: dict[str, list[datetime]] = {}
        self._first_t: dict[str, datetime] = {}
        if resume:
            rows = conn.execute(
                "SELECT drone_id, t FROM telemetry WHERE run_id = ? ORDER BY t", (run_id,)
            )
            for r in rows.fetchall():
                self._tel_times.setdefault(r["drone_id"], []).append(from_db(r["t"]))
            firsts = conn.execute(
                "SELECT drone_id, MIN(t) AS t FROM frames WHERE run_id = ? GROUP BY drone_id",
                (run_id,),
            )
            self._first_t = {r["drone_id"]: from_db(r["t"]) for r in firsts.fetchall()}
        self._since_commit = 0
        if agents is not None:
            agents.attach(self)

    # -- entry point -----------------------------------------------------------

    async def handle_async(self, result: RunResult, item: SyncOutput) -> None:
        """`handle`, plus the agents: the LLM extractor fallback when the lexicon parser finds
        nothing (EC-PARSE-12), and, in step mode, waiting for the agent work it queued."""
        parsed = None
        if self.agents is not None and isinstance(item, SyncedFrame):
            parsed = self.parser.parse(item.frame.description)
            if not parsed.detections:
                found = await self.agents.extract(item.frame)
                if found:
                    parsed = replace(parsed, detections=tuple(found))
        self.handle(result, item, parsed)
        if self.agents is not None:
            await self.agents.settle()

    def handle(
        self, result: RunResult, item: SyncOutput, parsed: ParseResult | None = None
    ) -> None:
        self.result = result
        event = item if isinstance(item, TelemetryEvent) else item.frame
        first = self._first_t.get(event.drone_id)
        if first is None or event.t < first:
            self._first_t[event.drone_id] = event.t
        if self.agents is not None:
            self.agents.on_event_time(event.t)  # closes summary windows before this event
        # Alerts with no new evidence for longer than their cooldown close themselves.
        self._apply_changes(result, [(c, None) for c in self.alerts.expire(event.t)])
        if isinstance(item, TelemetryEvent):
            self._handle_telemetry(result, item)
        else:
            self._handle_frame(result, item, parsed)
        self._since_commit += 1
        if self._since_commit >= COMMIT_EVERY:
            self.conn.commit()
            self._since_commit = 0

    # -- frames ------------------------------------------------------------------

    def _handle_frame(
        self, result: RunResult, synced: SyncedFrame, parsed: ParseResult | None = None
    ) -> None:
        frame, t = synced.frame, synced.frame.t
        zone = self.zones.resolve(synced.telemetry)
        if parsed is None:
            parsed = self.parser.parse(frame.description)
        frame_pk = db.insert_frame(
            self.conn,
            self.run_id,
            frame_id=frame.frame_id,
            drone_id=frame.drone_id,
            t=t,
            description=frame.description,
            image_ref=frame.image_ref,
            source=frame.source,
            zone=zone,
            mentioned_zones=parsed.mentioned_zones,
            telemetry=synced.telemetry,
            late=synced.late,
        )
        observations = self.tracker.observe(parsed.detections, frame.frame_id, zone, t)
        db.insert_detections(
            self.conn,
            self.run_id,
            frame_pk,
            t,
            zone,
            parsed.detections,
            [o.entity.entity_id for o in observations],
        )
        result.frames += 1
        result.detections += len(parsed.detections)
        self._publish(
            "frame",
            {
                "frame_id": frame.frame_id,
                "t": to_db(t),
                "zone": zone,
                "description": frame.description,
                "image_url": clip_url(frame.image_ref),
                "telemetry_missing": synced.telemetry_missing,
                "detections": [
                    {**o.detection.model_dump(mode="json"), "entity_id": o.entity.entity_id}
                    for o in observations
                ],
            },
        )

        # Memory: dwell timers, and entities leaving zones. Uncertain sightings ("possibly a
        # person") neither start nor extend a dwell, and don't count as leaving elsewhere; they
        # do count as "present", so they don't close a timer either.
        changes: list[tuple[AlertChange, RuleHit | None]] = []
        closed: list[DwellTimer] = []
        dwell_s: dict[str, float] = {}
        confident = [o for o in observations if o.detection.confidence >= DEFAULT_MIN_CONFIDENCE]
        for obs in confident:
            seconds, moved = self.dwell.observe(obs.entity.entity_id, zone, t)
            dwell_s[obs.entity.entity_id] = seconds
            for timer in moved:
                closed.append(timer)
                reason = f"moved to {self.prop.zone_name(zone)}"
                changes += self._left(timer, t, reason)
        present = {o.entity.entity_id for o in observations}
        for timer in self.dwell.zone_observed(zone, t, present):
            closed.append(timer)
            changes += self._left(timer, t, f"no longer at {self.prop.zone_name(zone)}")

        # Log lines only when something changed (no parked car every frame).
        for obs in observations:
            if obs.noteworthy:
                self._log(
                    result,
                    t,
                    "detection",
                    detection_line(obs.detection, zone, t, self.prop),
                    zone=zone,
                    frame_id=frame.frame_id,
                    entity_id=obs.entity.entity_id,
                )

        # Rules -> alerts.
        hits: list[RuleHit] = []
        for obs in observations:
            hits += self.engine.evaluate_observation(obs, dwell_s.get(obs.entity.entity_id, 0.0))
        hits += self.engine.evaluate_frame(frame, zone)
        if synced.telemetry_missing:
            gap = self._telemetry_gap(frame.drone_id, t)
            hits += self.engine.evaluate_gap(t, gap, zone, frame.frame_id, frame.drone_id)
        for hit in sorted(hits, key=lambda h: (-h.severity.rank, h.rule_id)):
            changes.append((self.alerts.handle_hit(hit), hit))
        self._apply_changes(result, changes, frame_id=frame.frame_id)
        if self.agents is not None:
            self.agents.on_observations(observations, zone, t)  # novelty triggers

        state.save_entities(self.conn, self.run_id, [o.entity for o in observations])
        open_timers = [self.dwell.timers[(o.entity.entity_id, zone)] for o in confident]
        state.save_dwell(self.conn, self.run_id, open_timers, closed)

    def _left(self, timer: DwellTimer, t: datetime, reason: str) -> list:
        """An entity left a zone: resolve its zone-bound alerts there."""
        return [
            (c, None) for c in self.alerts.resolve_on_leave(timer.entity_id, timer.zone, t, reason)
        ]

    def _telemetry_gap(self, drone_id: str, t: datetime) -> float:
        """Seconds since this drone's last telemetry at or before `t` (or since first seen)."""
        times = self._tel_times.get(drone_id, [])
        i = bisect.bisect_right(times, t)
        ref = times[i - 1] if i else self._first_t.get(drone_id)
        return 0.0 if ref is None else max((t - ref).total_seconds(), 0.0)

    # -- telemetry ---------------------------------------------------------------

    def _handle_telemetry(self, result: RunResult, tel: TelemetryEvent) -> None:
        db.insert_telemetry(self.conn, self.run_id, tel)
        bisect.insort(self._tel_times.setdefault(tel.drone_id, []), tel.t)
        result.telemetry += 1
        zone = self.zones.resolve(tel)
        self._publish("telemetry", {**tel.model_dump(mode="json"), "zone": zone})

        # Only this drone's own readings can clear its alerts.
        changes: list[tuple[AlertChange, RuleHit | None]] = []
        for rule in self.engine.of_kind("gap"):
            resumed = self.alerts.resolve_latched(rule.id, tel.drone_id, tel.t, "telemetry resumed")
            changes += [(c, None) for c in resumed]
        hits, recovered = self.engine.evaluate_telemetry(tel, zone)
        for rule_id in recovered:
            ok = self.alerts.resolve_latched(rule_id, tel.drone_id, tel.t, "reading recovered")
            changes += [(c, None) for c in ok]
        for hit in hits:
            changes.append((self.alerts.handle_hit(hit), hit))
        self._apply_changes(result, changes)

    # -- alerts ------------------------------------------------------------------

    def _apply_changes(
        self,
        result: RunResult,
        changes: list[tuple[AlertChange, RuleHit | None]],
        frame_id: int | None = None,
    ) -> None:
        for change, hit in changes:
            alert = change.alert
            if change.kind == "opened":
                self._log(
                    result,
                    alert.first_t,
                    "alert",
                    alert_line(alert.severity.value, alert.message),
                    zone=alert.zone,
                    frame_id=frame_id,
                    entity_id=alert.entity_id,
                )
            elif change.kind == "resolved":
                self._log(
                    result,
                    alert.resolved_t or alert.last_t,
                    "alert_resolved",
                    resolved_line(alert.message, change.note),
                    zone=alert.zone,
                    entity_id=alert.entity_id,
                )
            self._publish("alert", {"change": change.kind, **alert.model_dump(mode="json")})
            if hit is not None and change.kind in ("opened", "updated") and self.decision_hook:
                self.decision_hook(change, hit, self)
            if hit is not None and change.kind == "opened" and self.agents is not None:
                self.agents.on_alert_opened(alert, hit)

    def agent_change(self, change: AlertChange) -> None:
        """An agent (or an operator, through the API) opened or changed an alert: log and
        publish it like any other change."""
        result = self.result or RunResult(self.run_id, "running")
        alert = change.alert
        if change.kind == "opened":
            self._apply_changes(result, [(change, None)])
            return
        if alert.status == AlertStatus.RESOLVED and (
            change.kind == "resolved" or change.note == "suppressed"
        ):
            self._log(
                result,
                alert.resolved_t or alert.last_t,
                "alert_resolved",
                resolved_line(alert.message, alert.note),
                zone=alert.zone,
                entity_id=alert.entity_id,
            )
        self._publish("alert", {"change": change.kind, **alert.model_dump(mode="json")})

    def publish(self, topic: str, payload: Any) -> None:
        self._publish(topic, payload)

    # -- helpers -----------------------------------------------------------------

    def _log(
        self,
        result: RunResult,
        t: datetime,
        kind: str,
        text: str,
        *,
        zone: str | None = None,
        frame_id: int | None = None,
        entity_id: str | None = None,
    ) -> None:
        insert_event(
            self.conn,
            self.run_id,
            t=t,
            kind=kind,
            text=text,
            zone=zone,
            frame_id=frame_id,
            entity_id=entity_id,
        )
        result.log.append(text)
        self._publish("log", {"t": to_db(t), "kind": kind, "text": text, "frame_id": frame_id})

    def _publish(self, topic: str, payload: Any) -> None:
        if self.bus is not None:
            self.bus.publish(topic, payload)


async def run_scenario(
    conn: sqlite3.Connection,
    scenario: Scenario,
    prop: PropertyConfig,
    lexicon: Lexicon,
    *,
    rules: list[Rule] | None = None,
    controller: ReplayController | None = None,
    bus: EventBus | None = None,
    decision_hook: DecisionHook | None = None,
    agents: "AgentRunner | None" = None,
    mode: str = "live",
    run_id: int | None = None,
    on_pipeline: Callable[[Pipeline], None] | None = None,
) -> RunResult:
    """Replay a scenario through the pipeline and return what was stored.

    With `agents`, the run ends by waiting for pending agent work and writing the last window
    summary and the video summary (labelled partial if the replay was stopped, EC-SUM-04).
    `run_id` reuses a run row created beforehand (the API answers before the replay starts);
    `on_pipeline` receives the pipeline once it exists (the API acts on its live alerts)."""
    controller = controller or ReplayController(speed=None)
    rules = load_rules(prop, lexicon) if rules is None else rules
    if run_id is None:
        run_id = db.create_run(conn, scenario.id, scenario.title, mode, controller.speed)
    pipeline = Pipeline(
        conn, run_id, prop, lexicon, rules, bus=bus, decision_hook=decision_hook, agents=agents
    )
    result = RunResult(run_id=run_id, status="running", rejected=len(scenario.rejected))
    pipeline.result = result
    if on_pipeline is not None:
        on_pipeline(pipeline)
    for rec in scenario.rejected:
        db.insert_rejected(conn, run_id, rec.index, rec.reason, rec.raw)

    sync = Synchroniser(prop.thresholds.sync_tolerance_s, prop.thresholds.reorder_buffer_s)

    async def emit(event: Any) -> None:
        for item in sync.push(event):
            await pipeline.handle_async(result, item)

    try:
        status = await controller.replay(scenario.events, emit)
        for item in sync.flush():
            await pipeline.handle_async(result, item)
        result.status = status.value if status is ReplayStatus.STOPPED else "completed"
        if agents is not None:
            await agents.finish(result.status)
    except asyncio.CancelledError:  # e.g. server shutdown mid-replay
        result.status = "stopped"
        if agents is not None:
            agents.cancel()
        raise
    except Exception:
        result.status = "failed"
        if agents is not None:
            agents.cancel()
        raise
    finally:
        db.finish_run(conn, run_id, result.status)
        conn.commit()
    result.alerts = sorted(pipeline.alerts.alerts.values(), key=lambda a: a.alert_id or 0)
    return result
