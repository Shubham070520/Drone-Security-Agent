"""Frame-index queries by time, object, zone, entity and text (architecture §4.7, task 1.10).

Answers the [REQ] queries, e.g. "show all truck events", "frames between 00:00 and 01:00",
"everything at the gate", "anyone in a hoodie?".
"""

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime

from app.perception.parser_rules import Lexicon
from app.timeutil import from_db, to_db

DEFAULT_LIMIT = 100
MAX_LIMIT = 500  # EC-DB-05: results are always paginated


class QueryError(ValueError):
    """Invalid query parameters (mapped to HTTP 422 by the API)."""


@dataclass(frozen=True)
class FrameQuery:
    run_id: int | None = None
    start: datetime | None = None
    end: datetime | None = None
    object_type: str | None = None  # 'truck', 'pickups', 'vehicle', 'vehicle.truck', 'F150'
    zone: str | None = None
    entity_id: str | None = None
    text: str | None = None
    limit: int = DEFAULT_LIMIT
    offset: int = 0


@dataclass(frozen=True)
class DetectionRecord:
    type: str
    label: str
    colour: str | None
    make: str | None
    model: str | None
    plate: str | None
    clothing: list[str]
    action: str | None
    count: int
    confidence: float
    entity_id: str | None


@dataclass(frozen=True)
class FrameRecord:
    id: int
    run_id: int
    frame_id: int
    t: datetime
    description: str
    zone: str
    telemetry_missing: bool
    late: bool
    detections: list[DetectionRecord] = field(default_factory=list)
    image_ref: str | None = None
    source: str = "sim"


def resolve_object_type(term: str, lexicon: Lexicon) -> tuple[str, bool]:
    """Return (pattern, is_prefix). 'truck' and 'pickup' -> 'vehicle.truck' (EC-DB-09)."""
    cleaned = term.strip().lower()
    if not cleaned:
        raise QueryError("object type is empty")
    if cleaned in lexicon.types:
        return cleaned, False
    if cleaned in lexicon.categories:
        return cleaned, True
    canonical = lexicon.lookup_type(cleaned)
    if canonical is None:
        raise QueryError(f"unknown object type '{term}'")
    return canonical, False


def fts_expression(text: str) -> str:
    """Quote each word so user text can never be FTS5 syntax (EC-DB-02)."""
    words = re.findall(r"\w+", text.lower())
    if not words:
        raise QueryError("text query has no searchable words")
    return " ".join(f'"{w}"' for w in words)


def query_frames(conn: sqlite3.Connection, q: FrameQuery, lexicon: Lexicon) -> list[FrameRecord]:
    if q.start and q.end and q.start > q.end:
        raise QueryError("start must not be after end")  # EC-DB-04
    if not 1 <= q.limit <= MAX_LIMIT:
        raise QueryError(f"limit must be between 1 and {MAX_LIMIT}")
    if q.offset < 0:
        raise QueryError("offset must not be negative")

    where: list[str] = []
    params: list[object] = []
    if q.run_id is not None:
        where.append("f.run_id = ?")
        params.append(q.run_id)
    if q.start:
        where.append("f.t >= ?")
        params.append(to_db(q.start))
    if q.end:
        where.append("f.t <= ?")
        params.append(to_db(q.end))
    if q.zone:
        where.append("f.zone = ?")
        params.append(q.zone)
    if q.object_type:
        pattern, prefix = resolve_object_type(q.object_type, lexicon)
        if prefix:
            where.append(
                "EXISTS (SELECT 1 FROM detections d WHERE d.frame_pk = f.id AND d.category = ?)"
            )
        else:
            where.append(
                "EXISTS (SELECT 1 FROM detections d WHERE d.frame_pk = f.id AND d.type = ?)"
            )
        params.append(pattern)
    if q.entity_id:
        where.append(
            "EXISTS (SELECT 1 FROM detections d WHERE d.frame_pk = f.id AND d.entity_id = ?)"
        )
        params.append(q.entity_id)
    if q.text:
        where.append("f.id IN (SELECT rowid FROM frames_fts WHERE frames_fts MATCH ?)")
        params.append(fts_expression(q.text))

    sql = "SELECT * FROM frames f"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY f.t, f.id LIMIT ? OFFSET ?"
    params += [q.limit, q.offset]

    rows = conn.execute(sql, params).fetchall()
    detections = _detections_for(conn, [r["id"] for r in rows])
    return [
        FrameRecord(
            id=r["id"],
            run_id=r["run_id"],
            frame_id=r["frame_id"],
            t=from_db(r["t"]),
            description=r["description"],
            zone=r["zone"],
            telemetry_missing=bool(r["telemetry_missing"]),
            late=bool(r["late"]),
            detections=detections.get(r["id"], []),
            image_ref=r["image_ref"],
            source=r["source"],
        )
        for r in rows
    ]


def _detections_for(
    conn: sqlite3.Connection, frame_pks: list[int]
) -> dict[int, list[DetectionRecord]]:
    if not frame_pks:
        return {}
    marks = ",".join("?" * len(frame_pks))
    rows = conn.execute(
        f"SELECT * FROM detections WHERE frame_pk IN ({marks}) ORDER BY id", frame_pks
    ).fetchall()
    out: dict[int, list[DetectionRecord]] = {}
    for r in rows:
        out.setdefault(r["frame_pk"], []).append(
            DetectionRecord(
                type=r["type"],
                label=r["label"],
                colour=r["colour"],
                make=r["make"],
                model=r["model"],
                plate=r["plate"],
                clothing=json.loads(r["clothing"] or "[]"),
                action=r["action"],
                count=r["count"],
                confidence=r["confidence"],
                entity_id=r["entity_id"],
            )
        )
    return out
