"""SQLite access. Phase 0 has only start-up checks; the schema arrives in Phase 1 (task 1.9)."""

import sqlite3
from pathlib import Path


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
