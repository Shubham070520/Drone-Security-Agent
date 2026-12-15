"""Human-readable event log (architecture §4.6, §5.1; task 1.11).

Lines follow the assignment's examples, e.g. "Blue Ford F150 spotted at garage, 12:00."
Times are shown in the property's local time. Phase 2 adds entity context ("entered twice today").
"""

import sqlite3
from datetime import datetime, tzinfo

from app.models import Detection
from app.property import OUTSIDE_ZONE, UNKNOWN_ZONE, PropertyConfig
from app.timeutil import to_db

# Movement verbs read better with their own preposition ("entering through main gate").
_PREPOSITIONS = {"entering": "through", "leaving": "via"}


def where_phrase(zone: str, prop: PropertyConfig, preposition: str = "at") -> str:
    if zone == UNKNOWN_ZONE:
        return "at an unknown location"
    if zone == OUTSIDE_ZONE:
        return "outside the property"
    return f"{preposition} {prop.zone_name(zone)}"


def local_hhmm(t: datetime, tz: tzinfo) -> str:
    return t.astimezone(tz).strftime("%H:%M")


def detection_line(detection: Detection, zone: str, t: datetime, prop: PropertyConfig) -> str:
    verb = detection.action or "spotted"
    where = where_phrase(zone, prop, _PREPOSITIONS.get(verb, "at"))
    return f"{detection.label()} {verb} {where}, {local_hhmm(t, prop.tz)}."


def alert_line(severity: str, message: str) -> str:
    return f"ALERT {severity}: {message}"


def resolved_line(message: str, reason: str | None) -> str:
    return f"RESOLVED: {message}" + (f" ({reason})" if reason else "")


def insert_event(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    t: datetime,
    kind: str,
    text: str,
    zone: str | None = None,
    frame_id: int | None = None,
    entity_id: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO events (run_id, t, kind, entity_id, zone, frame_id, text) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (run_id, to_db(t), kind, entity_id, zone, frame_id, text),
    )


def run_log(conn: sqlite3.Connection, run_id: int) -> list[str]:
    rows = conn.execute(
        "SELECT text FROM events WHERE run_id = ? ORDER BY t, id", (run_id,)
    ).fetchall()
    return [r["text"] for r in rows]
