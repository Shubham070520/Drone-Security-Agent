"""REST endpoints under `/api` (architecture §4.9, tasks 5.1-5.4).

Conventions:
- Unknown run, alert, entity or decision -> 404 (EC-API-01); bad parameters -> 422 with the
  problem (EC-API-02, EC-DB-04); an illegal alert transition -> 409 (EC-ALERT-09); a limit
  reached -> 429 (EC-API-08, EC-QA-07).
- `run_id` is optional on read endpoints: the latest run is used.
- Lists are paginated with `limit` (capped) and `offset`; `next_offset` is null on the last page
  (EC-DB-05).
- Times are ISO 8601; a time without an offset is read in the property's timezone. Stored times
  are returned as UTC.
- No response carries the API key or the settings (I5, EC-API-10).
"""

import asyncio
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from app import __version__
from app.api.limits import DailyLimiter, client_id, spent_today
from app.api.runs import Mode, RunManager
from app.api.sse import stream_run
from app.clips import IMAGE_TYPES, clip_url, resolve_clip
from app.memory.state import load_entities
from app.memory.summaries import load_summaries
from app.perception.parser_rules import Lexicon
from app.property import PropertyConfig
from app.reasoning.alerts import AlertManager, AlertTransitionError, load_alerts
from app.reasoning.qa_agent import QAAgent
from app.reasoning.rules import Rule
from app.reasoning.tools import EntityArgs, ToolContext, ToolError, get_entity_history
from app.settings import Settings
from app.storage.decisions import load_decisions
from app.storage.index import MAX_LIMIT, FrameQuery, QueryError, query_frames
from app.timeutil import from_db, to_db

MAX_PAGE = 500


@dataclass
class ApiState:
    settings: Settings
    conn: sqlite3.Connection
    prop: PropertyConfig
    lexicon: Lexicon
    rules: list[Rule]
    runs: RunManager
    qa: QAAgent
    limiter: DailyLimiter = field(default_factory=DailyLimiter)
    ask_slots: asyncio.Semaphore | None = None

    @property
    def rules_by_id(self) -> dict[str, Rule]:
        return {r.id: r for r in self.rules}


def st(request: Request) -> ApiState:
    return request.app.state.api


router = APIRouter(prefix="/api")


# -- helpers -----------------------------------------------------------------------------


def _run_row(s: ApiState, run_id: int | None) -> sqlite3.Row:
    if run_id is None:
        row = s.conn.execute("SELECT * FROM runs ORDER BY run_id DESC LIMIT 1").fetchone()
        if row is None:
            raise HTTPException(404, "no runs yet")
        return row
    row = s.conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        raise HTTPException(404, f"no run {run_id}")
    return row


def _local(s: ApiState, value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=s.prop.tz)


def _range(s: ApiState, start: datetime | None, end: datetime | None):
    start, end = _local(s, start), _local(s, end)
    if start and end and start > end:
        raise HTTPException(422, "start must not be after end")  # EC-DB-04
    return start, end


def _page(items: list, limit: int, offset: int) -> dict[str, Any]:
    return {
        "items": items,
        "count": len(items),
        "offset": offset,
        "next_offset": offset + limit if len(items) == limit else None,
    }


def _run_info(s: ApiState, row: sqlite3.Row) -> dict[str, Any]:
    run_id = row["run_id"]
    count = lambda sql: s.conn.execute(sql, (run_id,)).fetchone()[0]  # noqa: E731
    info = {
        "run_id": run_id,
        "scenario_id": row["scenario_id"],
        "title": row["title"],
        "mode": row["mode"],
        "speed": row["speed"],
        "status": row["status"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "first_event_t": row["first_event_t"],
        "last_event_t": row["last_event_t"],
        "frames": count("SELECT COUNT(*) FROM frames WHERE run_id = ?"),
        "alerts": count("SELECT COUNT(*) FROM alerts WHERE run_id = ?"),
        "open_alerts": count(
            "SELECT COUNT(*) FROM alerts WHERE run_id = ? AND status != 'resolved'"
        ),
        "decisions": count("SELECT COUNT(*) FROM decisions WHERE run_id = ?"),
        "llm_cost_usd": round(
            s.conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM llm_calls WHERE run_id = ?", (run_id,)
            ).fetchone()[0],
            6,
        ),
    }
    active = s.runs.get(run_id)
    info["live"] = active.state if active else {"active": False}
    if active and active.note:
        info["note"] = active.note
    return info


def _who(s: ApiState, request: Request) -> str:
    return client_id(request, s.settings.trusted_proxy_hops, s.settings.client_ip_header)


def _alert_json(alert) -> dict[str, Any]:
    return alert.model_dump(mode="json")


def _row(r: sqlite3.Row) -> dict[str, Any]:
    return dict(r)


# -- meta --------------------------------------------------------------------------------


@router.get("/version")
async def version() -> dict[str, str]:
    return {"version": __version__}


@router.get("/clips/{path:path}")
async def clip_image(path: str) -> FileResponse:
    """Keyframe of a video scenario (only images under `scenarios/clips/`)."""
    target = resolve_clip(path)
    if target is None:
        raise HTTPException(404, "no such image")
    return FileResponse(
        target,
        media_type=IMAGE_TYPES[target.suffix.lower()],
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.get("/scenarios")
async def scenarios(request: Request) -> list[dict[str, Any]]:
    s = st(request)
    return [
        {
            "id": i.id,
            "title": i.title,
            "description": i.description,
            "events": i.events,
            "precomputed": i.precomputed,
        }
        for i in s.runs.scenarios.values()
    ]


@router.get("/status")
async def status(request: Request) -> dict[str, Any]:
    """What the dashboard needs to show its banner: is live mode available, and what's left."""
    s = st(request)
    spent = spent_today(s.conn)
    return {
        "live_available": s.runs.live_available,
        "llm_budget_usd": s.settings.daily_llm_budget_usd,
        "llm_spent_today_usd": round(spent, 6),
        "budget_reached": spent >= s.settings.daily_llm_budget_usd,
        "active_runs": s.runs.running(),
        "models": {w: c.model for w, c in s.runs.registry.configured().items()},
        "disabled_workloads": s.runs.registry.disabled,
        "property": {
            "name": s.prop.name,
            "timezone": s.prop.timezone,
            "zones": [{"id": z.id, "name": z.name} for z in s.prop.zones],
        },
    }


# -- runs ---------------------------------------------------------------------------------


class RunRequest(BaseModel):
    scenario_id: str = Field(min_length=1, max_length=100)
    mode: Mode = "precomputed"
    speed: float | None = Field(
        None, gt=0, le=3600, description="event-s per real s; none = instant"
    )


class RunControl(BaseModel):
    action: Literal["pause", "resume", "stop", "speed"]
    speed: float | None = Field(None, gt=0, le=3600)


@router.post("/runs", status_code=201)
async def start_run(body: RunRequest, request: Request) -> dict[str, Any]:
    s = st(request)
    if body.scenario_id not in s.runs.scenarios:
        raise HTTPException(422, f"unknown scenario '{body.scenario_id}'")
    if s.runs.running() >= s.settings.max_active_runs:
        raise HTTPException(429, "too many runs in progress; try again shortly")
    if body.mode == "live":
        if not s.runs.live_available:
            raise HTTPException(409, "live mode is not available on this server")
        if spent_today(s.conn) >= s.settings.daily_llm_budget_usd:
            raise HTTPException(429, "today's LLM budget is spent; pre-computed mode still works")
        who = _who(s, request)
        if not s.limiter.allow("live", who, s.settings.live_runs_per_client_per_day):
            raise HTTPException(429, "daily live-run limit reached; pre-computed mode still works")
    run = s.runs.start(body.scenario_id, body.mode, body.speed)
    return _run_info(s, _run_row(s, run.run_id))


@router.get("/runs")
async def list_runs(request: Request, limit: int = Query(20, ge=1, le=100)) -> list[dict]:
    s = st(request)
    rows = s.conn.execute("SELECT * FROM runs ORDER BY run_id DESC LIMIT ?", (limit,)).fetchall()
    return [_run_info(s, r) for r in rows]


@router.get("/runs/{run_id}")
async def get_run(run_id: int, request: Request) -> dict[str, Any]:
    s = st(request)
    return _run_info(s, _run_row(s, run_id))


@router.post("/runs/{run_id}/control")
async def control_run(run_id: int, body: RunControl, request: Request) -> dict[str, Any]:
    s = st(request)
    _run_row(s, run_id)
    run = s.runs.get(run_id)
    if run is None or run.done.is_set():
        raise HTTPException(409, f"run {run_id} is not in progress")
    if body.action == "speed" and body.speed is None:
        raise HTTPException(422, "speed is required for action 'speed'")
    s.runs.control(run, body.action, body.speed)
    return _run_info(s, _run_row(s, run_id))


@router.get("/runs/{run_id}/stream")
async def stream(
    run_id: int,
    request: Request,
    last_event_id: int | None = Query(None, ge=0),
    last_event_header: str | None = Header(None, alias="Last-Event-ID"),
) -> StreamingResponse:
    s = st(request)
    _run_row(s, run_id)
    last = last_event_id or 0
    if last_event_header and last_event_header.strip().isdigit():
        last = max(last, int(last_event_header))
    return StreamingResponse(
        stream_run(s.conn, run_id, s.runs.get(run_id), last, s.settings.sse_heartbeat_s),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/runs/{run_id}/decisions")
async def run_decisions(run_id: int, request: Request) -> list[dict[str, Any]]:
    s = st(request)
    _run_row(s, run_id)
    return load_decisions(s.conn, run_id)


# -- frame index, events, alerts, entities ------------------------------------------------


@router.get("/frames")
async def frames(
    request: Request,
    run_id: int | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    object: str | None = Query(None, max_length=50),
    zone: str | None = Query(None, max_length=50),
    entity_id: str | None = Query(None, max_length=50),
    q: str | None = Query(None, max_length=200),
    limit: int = Query(100, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    s = st(request)
    run = _run_row(s, run_id)
    start, end = _range(s, start, end)
    try:
        found = query_frames(
            s.conn,
            FrameQuery(
                run_id=run["run_id"],
                start=start,
                end=end,
                object_type=object,
                zone=zone,
                entity_id=entity_id,
                text=q,
                limit=limit,
                offset=offset,
            ),
            s.lexicon,
        )
    except QueryError as exc:
        raise HTTPException(422, str(exc)) from exc
    items = [
        {
            "frame_id": f.frame_id,
            "t": f.t.isoformat(),
            "local_time": f.t.astimezone(s.prop.tz).isoformat(timespec="seconds"),
            "zone": f.zone,
            "description": f.description,
            "image_url": clip_url(f.image_ref),
            "source": f.source,
            "telemetry_missing": f.telemetry_missing,
            "late": f.late,
            "detections": [d.__dict__ for d in f.detections],
        }
        for f in found
    ]
    return {"run_id": run["run_id"], **_page(items, limit, offset)}


@router.get("/events")
async def events(
    request: Request,
    run_id: int | None = None,
    kind: str | None = Query(None, max_length=30),
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = Query(200, ge=1, le=MAX_PAGE),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    s = st(request)
    run = _run_row(s, run_id)
    start, end = _range(s, start, end)
    sql = "SELECT t, kind, zone, entity_id, frame_id, text FROM events WHERE run_id = ?"
    params: list[Any] = [run["run_id"]]
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    if start:
        sql += " AND t >= ?"
        params.append(to_db(start))
    if end:
        sql += " AND t <= ?"
        params.append(to_db(end))
    rows = s.conn.execute(sql + " ORDER BY t, id LIMIT ? OFFSET ?", [*params, limit, offset])
    return {"run_id": run["run_id"], **_page([_row(r) for r in rows.fetchall()], limit, offset)}


@router.get("/alerts")
async def alerts(
    request: Request,
    run_id: int | None = None,
    status: Literal["open", "updated", "acknowledged", "resolved"] | None = None,
    limit: int = Query(200, ge=1, le=MAX_PAGE),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    s = st(request)
    run = _run_row(s, run_id)
    items = [a for a in load_alerts(s.conn, run["run_id"]) if status is None or a.status == status]
    page = items[offset : offset + limit]
    return {"run_id": run["run_id"], **_page([_alert_json(a) for a in page], limit, offset)}


def _alert_or_404(s: ApiState, alert_id: int):
    row = s.conn.execute("SELECT run_id FROM alerts WHERE alert_id = ?", (alert_id,)).fetchone()
    if row is None:
        raise HTTPException(404, f"no alert {alert_id}")
    return row["run_id"]


@router.get("/alerts/{alert_id}")
async def get_alert(alert_id: int, request: Request) -> dict[str, Any]:
    s = st(request)
    run_id = _alert_or_404(s, alert_id)
    [alert] = [a for a in load_alerts(s.conn, run_id) if a.alert_id == alert_id]
    decisions = [d for d in load_decisions(s.conn, run_id) if d["alert_id"] == alert_id]
    return {**_alert_json(alert), "run_id": run_id, "decisions": decisions}


class AlertAction(BaseModel):
    action: Literal["acknowledge", "resolve"]
    note: str | None = Field(None, max_length=300)


@router.patch("/alerts/{alert_id}")
async def update_alert(alert_id: int, body: AlertAction, request: Request) -> dict[str, Any]:
    s = st(request)
    run_id = _alert_or_404(s, alert_id)
    active = s.runs.get(run_id)
    live = active is not None and active.pipeline is not None and not active.done.is_set()
    if live:  # change the running pipeline's own alert, so it isn't overwritten later
        manager = active.pipeline.alerts  # type: ignore[union-attr]
    else:
        manager = AlertManager(s.conn, run_id, s.rules_by_id, load_alerts(s.conn, run_id))
    alert = manager.alerts[alert_id]
    try:
        if body.action == "acknowledge":
            change = manager.acknowledge(alert_id)
        else:
            now = active.controller.current_time if live else None  # type: ignore[union-attr]
            t = max(alert.last_t, now) if now else alert.last_t
            change = manager.resolve(alert_id, t, body.note or "resolved by operator")
    except AlertTransitionError as exc:
        raise HTTPException(409, str(exc)) from exc  # EC-ALERT-09
    if live:
        active.pipeline.agent_change(change)  # type: ignore[union-attr]
    s.conn.commit()
    return {**_alert_json(change.alert), "run_id": run_id}


def _entity_ctx(s: ApiState, run: sqlite3.Row) -> ToolContext:
    last = s.conn.execute(
        "SELECT MAX(t) AS t FROM frames WHERE run_id = ?", (run["run_id"],)
    ).fetchone()["t"]
    active = s.runs.get(run["run_id"])
    pipeline = active.pipeline if active else None
    return ToolContext(
        conn=s.conn,
        run_id=run["run_id"],
        prop=s.prop,
        lexicon=s.lexicon,
        now=from_db(last) if last else datetime.now(s.prop.tz),
        tracker=pipeline.tracker if pipeline else None,
        dwell=pipeline.dwell if pipeline else None,
    )


@router.get("/entities")
async def entities(request: Request, run_id: int | None = None) -> dict[str, Any]:
    s = st(request)
    run = _run_row(s, run_id)
    items = [
        {
            "entity_id": e.entity_id,
            "type": e.type,
            "label": e.label,
            "first_seen": e.first_seen.isoformat(),
            "last_seen": e.last_seen.isoformat(),
            "last_zone": e.last_zone,
            "visits_today": e.visits_today,
            "allow_listed": e.allow_listed,
        }
        for e in sorted(load_entities(s.conn, run["run_id"]), key=lambda e: e.first_seen)
    ]
    return {"run_id": run["run_id"], "items": items}


@router.get("/entities/{entity_id}")
async def entity(entity_id: str, request: Request, run_id: int | None = None) -> dict[str, Any]:
    s = st(request)
    run = _run_row(s, run_id)
    try:
        history = get_entity_history(_entity_ctx(s, run), EntityArgs(entity_id=entity_id))
    except ToolError as exc:
        raise HTTPException(404, f"no entity {entity_id} in run {run['run_id']}") from exc
    return {"run_id": run["run_id"], **history}


# -- agents: Q&A, summaries, decision traces -----------------------------------------------


class AskRequest(BaseModel):
    question: str = Field(min_length=1)
    run_id: int | None = None


@router.post("/ask")
async def ask(body: AskRequest, request: Request) -> dict[str, Any]:
    s = st(request)
    if len(body.question) > s.settings.max_question_chars:  # EC-QA-06
        raise HTTPException(413, f"question longer than {s.settings.max_question_chars} chars")
    if body.run_id is None and s.conn.execute("SELECT 1 FROM runs LIMIT 1").fetchone() is None:
        return {"answer": "There is no recorded data yet.", "status": "no_data", "citations": []}
    run = _run_row(s, body.run_id)
    if s.qa.router is not None:  # questions that may call a model count against the limits
        if spent_today(s.conn) >= s.settings.daily_llm_budget_usd:
            raise HTTPException(429, "today's LLM budget is spent")
        who = _who(s, request)
        if not s.limiter.allow("ask", who, s.settings.ask_per_client_per_day):
            raise HTTPException(429, "daily question limit reached")
    slots = s.ask_slots
    if slots is not None and slots.locked():
        raise HTTPException(429, "too many questions at once; try again shortly")  # EC-QA-07
    if slots is None:
        slots = asyncio.Semaphore(1)
    async with slots:
        result = await s.qa.ask(s.conn, run["run_id"], body.question, s.prop, s.lexicon)
    s.conn.commit()
    return {
        "run_id": run["run_id"],
        "answer": result.answer,
        "status": result.status,
        "model": result.model,
        "decision_id": result.decision_id,
        "citations": [c.__dict__ for c in result.citations],
    }


@router.get("/summary")
async def summary(request: Request, run_id: int | None = None) -> dict[str, Any]:
    s = st(request)
    run = _run_row(s, run_id)
    rows = load_summaries(s.conn, run["run_id"])
    video = next((r for r in rows if r["kind"] == "video"), None)
    return {
        "run_id": run["run_id"],
        "video": video,
        "windows": [r for r in rows if r["kind"] == "window"],
    }


@router.get("/decisions/{decision_id}")
async def decision(decision_id: int, request: Request) -> dict[str, Any]:
    s = st(request)
    row = s.conn.execute("SELECT * FROM decisions WHERE id = ?", (decision_id,)).fetchone()
    if row is None:
        raise HTTPException(404, f"no decision {decision_id}")
    d = dict(row)
    for key in ("tool_trace", "output", "usage"):
        d[key] = json.loads(d[key]) if d[key] else None
    calls = s.conn.execute(
        "SELECT id, t, workload, model, provider, generation_id, input_tokens, output_tokens, "
        "cached_tokens, cost_usd, latency_ms, finish_reason, status, error FROM llm_calls "
        "WHERE decision_id = ? ORDER BY id",
        (decision_id,),
    ).fetchall()
    d["llm_calls"] = [_row(c) for c in calls]
    escalations = s.conn.execute(
        "SELECT id FROM decisions WHERE parent_id = ? ORDER BY id", (decision_id,)
    ).fetchall()
    d["escalations"] = [r["id"] for r in escalations]
    return d
