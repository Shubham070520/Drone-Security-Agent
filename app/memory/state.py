"""Working-memory persistence and reload (architecture §4.3, §10; task 2.3).

Entities and open dwell timers are written as they change, so a restarted process continues the
same run with the same entities, visit counts and timers (EC-ENT-11). Alerts persist themselves
through the alert manager.
"""

import json
import sqlite3
from collections.abc import Iterable

from app.memory.dwell import DwellTimer
from app.memory.tracker import Entity
from app.timeutil import from_db, to_db


def save_entities(conn: sqlite3.Connection, run_id: int, entities: Iterable[Entity]) -> None:
    conn.executemany(
        "INSERT INTO entities (run_id, entity_id, type, category, signature, label, first_seen, "
        "last_seen, visits_today, visit_count, allow_listed, state) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (run_id, entity_id) DO UPDATE SET type = excluded.type, "
        "signature = excluded.signature, label = excluded.label, last_seen = excluded.last_seen, "
        "visits_today = excluded.visits_today, visit_count = excluded.visit_count, "
        "allow_listed = excluded.allow_listed, state = excluded.state",
        [
            (
                run_id,
                e.entity_id,
                e.type,
                e.category,
                e.signature,
                e.label,
                to_db(e.first_seen),
                to_db(e.last_seen),
                e.visits_today,
                e.visit_count,
                int(e.allow_listed),
                json.dumps(e.to_state()),
            )
            for e in entities
        ],
    )


def save_dwell(
    conn: sqlite3.Connection,
    run_id: int,
    open_timers: Iterable[DwellTimer],
    closed: Iterable[DwellTimer],
) -> None:
    conn.executemany(
        "DELETE FROM dwell_timers WHERE run_id = ? AND entity_id = ? AND zone = ?",
        [(run_id, t.entity_id, t.zone) for t in closed],
    )
    conn.executemany(
        "INSERT INTO dwell_timers (run_id, entity_id, zone, start_t, last_seen) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (run_id, entity_id, zone) DO UPDATE SET start_t = excluded.start_t, "
        "last_seen = excluded.last_seen",
        [(run_id, t.entity_id, t.zone, to_db(t.start), to_db(t.last_seen)) for t in open_timers],
    )


def load_entities(conn: sqlite3.Connection, run_id: int) -> list[Entity]:
    rows = conn.execute(
        "SELECT state FROM entities WHERE run_id = ? AND state IS NOT NULL ORDER BY entity_id",
        (run_id,),
    ).fetchall()
    return [Entity.from_state(json.loads(r["state"])) for r in rows]


def load_dwell(conn: sqlite3.Connection, run_id: int) -> list[DwellTimer]:
    rows = conn.execute("SELECT * FROM dwell_timers WHERE run_id = ?", (run_id,)).fetchall()
    return [
        DwellTimer(r["entity_id"], r["zone"], from_db(r["start_t"]), from_db(r["last_seen"]))
        for r in rows
    ]
