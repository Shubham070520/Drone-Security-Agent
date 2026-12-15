"""The seven application tools the agents may call (architecture §4.5, task 3.7).

All read-only except `raise_alert`, which goes through the alert manager (so the hard-rule
guardrail still applies). Results are plain JSON-able dicts; the tool executor wraps them as
data before they reach a model. Times shown to the model are property-local ISO strings.
"""

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.memory.dwell import DwellTracker
from app.memory.state import load_entities
from app.memory.tracker import Entity, EntityTracker, Observation
from app.models import Decision, Detection, Severity
from app.perception.parser_rules import Lexicon
from app.property import PropertyConfig
from app.reasoning.alerts import AlertChange, AlertManager, load_alerts
from app.reasoning.rules import RuleEngine
from app.storage.index import FrameQuery, QueryError, query_frames
from app.timeutil import from_db, to_db

MAX_FRAMES = 50


@dataclass
class ToolContext:
    conn: sqlite3.Connection
    run_id: int
    prop: PropertyConfig
    lexicon: Lexicon
    now: datetime  # event time of the investigation: tools never look into the future
    engine: RuleEngine | None = None
    dwell: DwellTracker | None = None
    tracker: EntityTracker | None = None
    alerts: AlertManager | None = None
    # Phase 4: alert changes made by `raise_alert` are reported here (to log and publish them),
    # and one investigation may open at most this many new alerts (EC-INJ-02).
    on_change: Callable[[AlertChange], None] | None = None
    new_alerts_left: int = 1

    def local(self, t: datetime) -> str:
        return t.astimezone(self.prop.tz).isoformat(timespec="seconds")

    def parse_time(self, value: str | None) -> datetime | None:
        if value is None:
            return None
        t = datetime.fromisoformat(value)
        return t if t.tzinfo else t.replace(tzinfo=self.prop.tz)

    def entity(self, entity_id: str) -> Entity | None:
        if self.tracker is not None:
            return self.tracker.entities.get(entity_id)
        return next(
            (e for e in load_entities(self.conn, self.run_id) if e.entity_id == entity_id), None
        )


class ToolError(ValueError):
    """A tool could not do what was asked; the message goes back to the model."""


# -- argument models -------------------------------------------------------------


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QueryFramesArgs(_Args):
    start: str | None = Field(None, description="ISO time, property-local if no offset")
    end: str | None = Field(None, description="ISO time, property-local if no offset")
    object: str | None = Field(None, description="e.g. person, truck, vehicle, F150")
    zone: str | None = Field(None, description="zone id, e.g. gate, garage")
    entity_id: str | None = None
    text: str | None = Field(None, description="words to search in frame descriptions")
    limit: int = Field(20, ge=1, le=MAX_FRAMES)


class EntityArgs(_Args):
    entity_id: str


class RecentEventsArgs(_Args):
    window_s: int = Field(900, ge=1, le=86400)
    zone: str | None = None


class NoArgs(_Args):
    pass


class SummariesArgs(_Args):
    start: str | None = None
    end: str | None = None


class RaiseAlertArgs(_Args):
    severity: Severity
    message: str = Field(min_length=1, max_length=300)
    rationale: str = Field(min_length=1, max_length=1000)
    recommendation: str = Field(min_length=1, max_length=500)
    zone: str | None = None
    entity_id: str | None = None
    evidence_frame_ids: list[int] = Field(default_factory=list, max_length=20)
    related_alert_id: int | None = Field(
        None, description="update this alert instead of opening one"
    )


# -- tools ---------------------------------------------------------------------------


def query_frames_tool(ctx: ToolContext, a: QueryFramesArgs) -> dict[str, Any]:
    end = ctx.parse_time(a.end) or ctx.now
    end = min(end, ctx.now)
    start = ctx.parse_time(a.start)
    if start is not None and start > end:
        raise ToolError("start is after end (or in the future)")  # EC-AGENT-09
    try:
        frames = query_frames(
            ctx.conn,
            FrameQuery(
                run_id=ctx.run_id,
                start=start,
                end=end,
                object_type=a.object,
                zone=a.zone,
                entity_id=a.entity_id,
                text=a.text,
                limit=a.limit,
            ),
            ctx.lexicon,
        )
    except QueryError as exc:
        raise ToolError(str(exc)) from exc
    return {
        "frames": [
            {
                "frame_id": f.frame_id,
                "time": ctx.local(f.t),
                "zone": f.zone,
                "description": f.description,
                "objects": [
                    {"label": d.label, "type": d.type, "entity_id": d.entity_id}
                    for d in f.detections
                ],
            }
            for f in frames
        ],
        "count": len(frames),
        "limit": a.limit,
    }


def get_entity_history(ctx: ToolContext, a: EntityArgs) -> dict[str, Any]:
    e = ctx.entity(a.entity_id)
    if e is None:
        raise ToolError(f"no entity {a.entity_id}")
    alerts = [
        {
            "alert_id": al.alert_id,
            "rule": al.rule_id,
            "message": al.message,
            "status": al.status.value,
        }
        for al in load_alerts(ctx.conn, ctx.run_id)
        if al.entity_id == e.entity_id
    ]
    dwell = []
    if ctx.dwell is not None:
        dwell = [
            {"zone": t.zone, "seconds": int(t.seconds(ctx.now)), "since": ctx.local(t.start)}
            for (eid, _), t in ctx.dwell.timers.items()
            if eid == e.entity_id
        ]
    return {
        "entity_id": e.entity_id,
        "label": e.label,
        "type": e.type,
        "attributes": {
            "colour": e.colour,
            "make": e.make,
            "model": e.model,
            "plate": e.plate,
            "clothing": e.clothing,
            "group_size": e.group_size,
        },
        "allow_listed": e.allow_listed,
        "allow_list_label": e.allow_label,
        "first_seen": ctx.local(e.first_seen),
        "last_seen": ctx.local(e.last_seen),
        "last_zone": e.last_zone,
        "visits_today": e.visits_today,
        "zones_seen": {zone: frames for zone, frames in e.recent_frames.items()},
        "open_dwell": dwell,
        "alerts": alerts,
    }


def get_recent_events(ctx: ToolContext, a: RecentEventsArgs) -> dict[str, Any]:
    lo = to_db(ctx.now - timedelta(seconds=a.window_s))
    sql = (
        "SELECT t, kind, zone, entity_id, frame_id, text FROM events "
        "WHERE run_id = ? AND t >= ? AND t <= ?"
    )
    params: list[Any] = [ctx.run_id, lo, to_db(ctx.now)]
    if a.zone:
        sql += " AND zone = ?"
        params.append(a.zone)
    rows = ctx.conn.execute(sql + " ORDER BY t, id LIMIT 100", params).fetchall()
    return {
        "events": [
            {
                "time": ctx.local(from_db(r["t"])),
                "kind": r["kind"],
                "zone": r["zone"],
                "entity_id": r["entity_id"],
                "frame_id": r["frame_id"],
                "text": r["text"],
            }
            for r in rows
        ]
    }


def get_property_context(ctx: ToolContext, a: NoArgs) -> dict[str, Any]:
    p = ctx.prop
    return {
        "property": p.name,
        "timezone": p.timezone,
        "zones": [{"id": z.id, "name": z.name} for z in p.zones],
        "night_window": {
            "start": p.thresholds.night_window.start.isoformat("minutes"),
            "end": p.thresholds.night_window.end.isoformat("minutes"),
        },
        "allow_list": [{"label": e.label, "type": e.type, "role": e.role} for e in p.allow_list],
        "schedules": list(p.schedules),
        "now": ctx.local(ctx.now),
    }


def get_summaries(ctx: ToolContext, a: SummariesArgs) -> dict[str, Any]:
    start = ctx.parse_time(a.start)
    end = min(ctx.parse_time(a.end) or ctx.now, ctx.now)
    sql = (
        "SELECT start_t, end_t, text FROM summaries WHERE run_id = ? AND end_t <= ? "
        "AND kind = 'window' AND status = 'ok'"
    )
    params: list[Any] = [ctx.run_id, to_db(end)]
    if start:
        sql += " AND start_t >= ?"
        params.append(to_db(start))
    rows = ctx.conn.execute(sql + " ORDER BY start_t LIMIT 50", params).fetchall()
    return {
        "summaries": [
            {
                "start": ctx.local(from_db(r["start_t"])),
                "end": ctx.local(from_db(r["end_t"])),
                "text": r["text"],
            }
            for r in rows
        ]
    }


def evaluate_rules(ctx: ToolContext, a: EntityArgs) -> dict[str, Any]:
    if ctx.engine is None:
        raise ToolError("rule engine not available")
    e = ctx.entity(a.entity_id)
    if e is None:
        raise ToolError(f"no entity {a.entity_id}")
    detection = Detection(
        type=e.type,
        colour=e.colour,
        make=e.make,
        model=e.model,
        clothing=tuple(e.clothing),
        count=e.group_size,
        confidence=max(e.confidence, 0.0),
    )
    obs = Observation(e, detection, -1, e.last_zone, ctx.now, False, False, False, False)
    dwell = 0.0
    if ctx.dwell is not None and (e.entity_id, e.last_zone) in ctx.dwell.timers:
        dwell = ctx.dwell.timers[(e.entity_id, e.last_zone)].seconds(ctx.now)
    hits = ctx.engine.evaluate_observation(obs, dwell)
    return {
        "entity_id": e.entity_id,
        "zone": e.last_zone,
        "dwell_seconds": int(dwell),
        "matching_rules": [
            {
                "rule_id": h.rule_id,
                "severity": h.severity.value,
                "hard": h.hard,
                "message": h.template_message,
            }
            for h in hits
        ],
    }


def existing_frame_ids(ctx: ToolContext, frame_ids: list[int]) -> list[int]:
    """Frame IDs that exist in this run and aren't in the future (EC-AGENT-12)."""
    if not frame_ids:
        return []
    marks = ",".join("?" * len(frame_ids))
    rows = ctx.conn.execute(
        f"SELECT frame_id FROM frames WHERE run_id = ? AND t <= ? AND frame_id IN ({marks})",
        (ctx.run_id, to_db(ctx.now), *frame_ids),
    ).fetchall()
    found = {r["frame_id"] for r in rows}
    return [f for f in dict.fromkeys(frame_ids) if f in found]


def raise_alert(ctx: ToolContext, a: RaiseAlertArgs) -> dict[str, Any]:
    if ctx.alerts is None:
        raise ToolError("alerts are not writable here")
    evidence = existing_frame_ids(ctx, a.evidence_frame_ids)
    if a.related_alert_id is not None:
        if a.related_alert_id not in ctx.alerts.alerts:
            raise ToolError(f"no alert {a.related_alert_id} in this run")  # EC-AGENT-13
        decision = Decision(
            action="update_existing",
            severity=a.severity,
            message=a.message,
            rationale=a.rationale,
            recommendation=a.recommendation,
            evidence_frame_ids=evidence,
            related_alert_id=a.related_alert_id,
        )
        result = ctx.alerts.apply_decision(a.related_alert_id, decision)
        if ctx.on_change is not None and result.alert is not None:
            ctx.on_change(AlertChange("decision", result.alert, result.note))
        return {"outcome": result.outcome, "alert_id": a.related_alert_id, "note": result.note}
    # A new alert must point at real frames, and an investigation may open only one, so text in
    # a frame can't make the agent flood the operator with invented alerts (EC-INJ-02).
    if not evidence:
        raise ToolError("a new alert needs evidence_frame_ids of frames that exist in this run")
    if ctx.new_alerts_left <= 0:
        raise ToolError("this investigation has already opened an alert")
    ctx.new_alerts_left -= 1
    change = ctx.alerts.open_agent_alert(
        t=ctx.now,
        severity=a.severity,
        message=a.message,
        rationale=a.rationale,
        recommendation=a.recommendation,
        zone=a.zone,
        entity_id=a.entity_id if a.entity_id and ctx.entity(a.entity_id) else None,
        evidence_frame_ids=evidence,
    )
    if ctx.on_change is not None:
        ctx.on_change(change)
    return {"outcome": "opened", "alert_id": change.alert.alert_id}


# -- registry -------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    args: type[_Args]
    fn: Callable[[ToolContext, Any], dict[str, Any]]
    writes: bool = False

    def schema(self) -> dict[str, Any]:
        return self.args.model_json_schema()


TOOLS: dict[str, ToolDef] = {
    t.name: t
    for t in (
        ToolDef(
            "query_frames",
            "Search the frame index by time range, object type, zone, entity or text. Returns "
            "matching frames (oldest first) with their detected objects.",
            QueryFramesArgs,
            query_frames_tool,
        ),
        ToolDef(
            "get_entity_history",
            "Everything remembered about one tracked entity: attributes, allow-list status, "
            "visits today, zones and frames seen, current dwell, and its alerts.",
            EntityArgs,
            get_entity_history,
        ),
        ToolDef(
            "get_recent_events",
            "The event log (sightings and alerts) for the last `window_s` seconds, optionally "
            "for one zone.",
            RecentEventsArgs,
            get_recent_events,
        ),
        ToolDef(
            "get_property_context",
            "Zones, night window, allow-listed vehicles/people and schedules for the property.",
            NoArgs,
            get_property_context,
        ),
        ToolDef(
            "get_summaries",
            "Rolling summaries of earlier activity, optionally within a time range.",
            SummariesArgs,
            get_summaries,
        ),
        ToolDef(
            "evaluate_rules",
            "Re-check which security/safety rules currently match an entity, with its dwell.",
            EntityArgs,
            evaluate_rules,
        ),
        ToolDef(
            "raise_alert",
            "Open a new alert, or update an existing one by `related_alert_id`. Hard-rule alerts "
            "cannot be suppressed or downgraded.",
            RaiseAlertArgs,
            raise_alert,
            writes=True,
        ),
    )
}

READ_ONLY = frozenset(name for name, t in TOOLS.items() if not t.writes)
ALLOWED: dict[str, frozenset[str]] = {
    "decision": frozenset(TOOLS),
    "qa": READ_ONLY,  # Q&A can never change alerts (EC-INJ-04)
    "summary": frozenset(),
    "extraction": frozenset(),
    "vision": frozenset(),
}


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)
