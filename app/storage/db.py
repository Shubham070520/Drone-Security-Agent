"""SQLite access: start-up checks, connections, migrations, writes (architecture §4.7, task 1.9)."""

import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from app.models import Detection, TelemetryEvent
from app.timeutil import to_db

SCHEMA_DIR = Path(__file__).parent
# (version, file). Append new migrations; never edit an applied one (EC-DB-06).
MIGRATIONS: list[tuple[int, str]] = [
    (1, "schema.sql"),
    (2, "migration_002_memory.sql"),
    (3, "migration_003_alert_drone.sql"),
    (4, "migration_004_agents.sql"),
    (5, "migration_005_run_events.sql"),
]


class StorageError(RuntimeError):
    """Raised when the database cannot be used as configured."""


def check_fts5() -> None:
    """Fail loudly if this Python's SQLite lacks FTS5 (edge case EC-DB-03)."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE fts_probe USING fts5(body)")
    except sqlite3.OperationalError as exc:
        raise StorageError(
            f"SQLite {sqlite3.sqlite_version} has no FTS5 support; the frame index needs it"
        ) from exc
    finally:
        conn.close()


def prepare_database_path(path: Path) -> None:
    """Create the database's parent directory and check it is writable."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
        conn.execute("SELECT 1")
        conn.close()
    except (OSError, sqlite3.Error) as exc:
        raise StorageError(f"cannot open database at {path}: {exc}") from exc


def connect(path: Path | str) -> sqlite3.Connection:
    """Open a connection with WAL, foreign keys and a busy timeout, and apply migrations."""
    path_str = str(path)
    if path_str != ":memory:":
        Path(path_str).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path_str, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    if path_str != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")  # EC-DB-01: readers don't block the writer
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> list[int]:
    """Apply pending migrations in order; returns the versions applied."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT)"
    )
    done = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    applied = []
    for version, filename in MIGRATIONS:
        if version in done:
            continue
        script = (SCHEMA_DIR / filename).read_text(encoding="utf-8")
        stamp = to_db(datetime.now(UTC))
        # Schema change and version record commit together, so a crash can't half-apply one.
        conn.executescript(
            f"BEGIN;\n{script}\n"
            f"INSERT INTO schema_migrations (version, applied_at) VALUES ({version}, '{stamp}');\n"
            "COMMIT;"
        )
        applied.append(version)
    return applied


# -- writes -------------------------------------------------------------------


def create_run(
    conn: sqlite3.Connection, scenario_id: str, title: str, mode: str, speed: float | None
) -> int:
    cur = conn.execute(
        "INSERT INTO runs (scenario_id, title, mode, speed, status, started_at) "
        "VALUES (?, ?, ?, ?, 'running', ?)",
        (scenario_id, title, mode, speed, to_db(datetime.now(UTC))),
    )
    return int(cur.lastrowid)  # type: ignore[arg-type]


def finish_run(conn: sqlite3.Connection, run_id: int, status: str) -> None:
    conn.execute(
        "UPDATE runs SET status = ?, finished_at = ?, "
        "first_event_t = (SELECT MIN(t) FROM frames WHERE run_id = ?), "
        "last_event_t = (SELECT MAX(t) FROM frames WHERE run_id = ?) WHERE run_id = ?",
        (status, to_db(datetime.now(UTC)), run_id, run_id, run_id),
    )


def insert_rejected(
    conn: sqlite3.Connection, run_id: int, record_no: int, reason: str, raw: object
) -> None:
    conn.execute(
        "INSERT INTO rejected_records (run_id, record_no, reason, raw) VALUES (?, ?, ?, ?)",
        (run_id, record_no, reason, json.dumps(raw, default=str)),
    )


def insert_frame(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    frame_id: int,
    drone_id: str,
    t: datetime,
    description: str,
    image_ref: str | None,
    source: str,
    zone: str,
    mentioned_zones: Iterable[str],
    telemetry: TelemetryEvent | None,
    late: bool,
) -> int:
    cur = conn.execute(
        "INSERT INTO frames (run_id, frame_id, drone_id, t, description, image_ref, source, zone, "
        "mentioned_zones, lat, lon, alt_m, telemetry_missing, late) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run_id,
            frame_id,
            drone_id,
            to_db(t),
            description,
            image_ref,
            source,
            zone,
            json.dumps(list(mentioned_zones)),
            telemetry.lat if telemetry else None,
            telemetry.lon if telemetry else None,
            telemetry.alt_m if telemetry else None,
            int(telemetry is None),
            int(late),
        ),
    )
    return int(cur.lastrowid)  # type: ignore[arg-type]


def insert_telemetry(conn: sqlite3.Connection, run_id: int, tel: TelemetryEvent) -> None:
    conn.execute(
        "INSERT INTO telemetry (run_id, drone_id, t, lat, lon, alt_m, heading_deg, battery_pct, "
        "gps_fix, zone_hint, invalid_fields) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run_id,
            tel.drone_id,
            to_db(tel.t),
            tel.lat,
            tel.lon,
            tel.alt_m,
            tel.heading_deg,
            tel.battery_pct,
            tel.gps_fix,
            tel.zone_hint,
            json.dumps(list(tel.invalid_fields)),
        ),
    )


def insert_detections(
    conn: sqlite3.Connection,
    run_id: int,
    frame_pk: int,
    t: datetime,
    zone: str,
    detections: Iterable[Detection],
    entity_ids: Iterable[str | None] | None = None,
) -> None:
    detections = list(detections)
    ids = list(entity_ids) if entity_ids is not None else [None] * len(detections)
    conn.executemany(
        "INSERT INTO detections (run_id, frame_pk, t, type, category, label, colour, make, model, "
        "plate, plate_partial, clothing, action, count, confidence, zone, entity_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                run_id,
                frame_pk,
                to_db(t),
                d.type,
                d.category,
                d.label(),
                d.colour,
                d.make,
                d.model,
                d.plate,
                int(d.plate_partial),
                json.dumps(list(d.clothing)),
                d.action,
                d.count,
                d.confidence,
                zone,
                entity_id,
            )
            for d, entity_id in zip(detections, ids, strict=True)
        ],
    )
