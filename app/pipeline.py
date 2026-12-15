"""Pipeline: ingest -> sync -> zones -> parser -> storage -> event log (architecture §3).

Phase 1 covers perception and indexing. Phase 2 (task 2.8) adds memory, rules and alerts at the
marked hook; Phase 4 plugs the decision agent in after the alert manager.
"""

import sqlite3
from dataclasses import dataclass, field
from typing import Any

from app.ingest.bus import EventBus
from app.ingest.clock import ReplayController, ReplayStatus
from app.ingest.scenario_loader import Scenario
from app.models import TelemetryEvent
from app.perception.parser_rules import DetectionParser, Lexicon
from app.perception.sync import SyncedFrame, Synchroniser, SyncOutput
from app.perception.zones import ZoneResolver
from app.property import PropertyConfig
from app.storage import db
from app.storage.events import detection_line, insert_event
from app.timeutil import to_db

COMMIT_EVERY = 200


@dataclass
class RunResult:
    run_id: int
    status: str
    frames: int = 0
    telemetry: int = 0
    detections: int = 0
    rejected: int = 0
    log: list[str] = field(default_factory=list)


class Pipeline:
    def __init__(
        self,
        conn: sqlite3.Connection,
        prop: PropertyConfig,
        lexicon: Lexicon,
        bus: EventBus | None = None,
    ) -> None:
        self.conn = conn
        self.prop = prop
        self.bus = bus
        self.zones = ZoneResolver(prop.zones)
        self.parser = DetectionParser(lexicon, zone_aliases=prop.zone_aliases())
        self._since_commit = 0

    def handle(self, result: RunResult, item: SyncOutput) -> None:
        if isinstance(item, TelemetryEvent):
            db.insert_telemetry(self.conn, result.run_id, item)
            result.telemetry += 1
            self._publish("telemetry", item.model_dump(mode="json"))
        else:
            self._handle_frame(result, item)
        # Phase 2 hook: memory update -> rule evaluation -> alert manager.
        self._since_commit += 1
        if self._since_commit >= COMMIT_EVERY:
            self.conn.commit()
            self._since_commit = 0

    def _handle_frame(self, result: RunResult, synced: SyncedFrame) -> None:
        frame = synced.frame
        zone = self.zones.resolve(synced.telemetry)
        parsed = self.parser.parse(frame.description)
        frame_pk = db.insert_frame(
            self.conn,
            result.run_id,
            frame_id=frame.frame_id,
            drone_id=frame.drone_id,
            t=frame.t,
            description=frame.description,
            image_ref=frame.image_ref,
            source=frame.source,
            zone=zone,
            mentioned_zones=parsed.mentioned_zones,
            telemetry=synced.telemetry,
            late=synced.late,
        )
        db.insert_detections(self.conn, result.run_id, frame_pk, frame.t, zone, parsed.detections)
        result.frames += 1
        result.detections += len(parsed.detections)
        self._publish(
            "frame",
            {
                "frame_id": frame.frame_id,
                "t": to_db(frame.t),
                "zone": zone,
                "description": frame.description,
                "telemetry_missing": synced.telemetry_missing,
                "detections": [d.model_dump(mode="json") for d in parsed.detections],
            },
        )
        for detection in parsed.detections:
            line = detection_line(detection, zone, frame.t, self.prop)
            insert_event(
                self.conn,
                result.run_id,
                t=frame.t,
                kind="detection",
                text=line,
                zone=zone,
                frame_id=frame.frame_id,
            )
            result.log.append(line)
            self._publish("log", {"t": to_db(frame.t), "text": line, "frame_id": frame.frame_id})

    def _publish(self, topic: str, payload: Any) -> None:
        if self.bus is not None:
            self.bus.publish(topic, payload)


async def run_scenario(
    conn: sqlite3.Connection,
    scenario: Scenario,
    prop: PropertyConfig,
    lexicon: Lexicon,
    *,
    controller: ReplayController | None = None,
    bus: EventBus | None = None,
    mode: str = "live",
) -> RunResult:
    """Replay a scenario through the pipeline and return what was stored."""
    controller = controller or ReplayController(speed=None)
    pipeline = Pipeline(conn, prop, lexicon, bus)
    run_id = db.create_run(conn, scenario.id, scenario.title, mode, controller.speed)
    result = RunResult(run_id=run_id, status="running", rejected=len(scenario.rejected))
    for rec in scenario.rejected:
        db.insert_rejected(conn, run_id, rec.index, rec.reason, rec.raw)

    sync = Synchroniser(prop.thresholds.sync_tolerance_s, prop.thresholds.reorder_buffer_s)

    def emit(event: Any) -> None:
        for item in sync.push(event):
            pipeline.handle(result, item)

    try:
        status = await controller.replay(scenario.events, emit)
        for item in sync.flush():
            pipeline.handle(result, item)
        result.status = status.value if status is ReplayStatus.STOPPED else "completed"
    except Exception:
        result.status = "failed"
        raise
    finally:
        db.finish_run(conn, run_id, result.status)
        conn.commit()
    return result
