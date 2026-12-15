from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.perception.parser_rules import Lexicon
from app.storage import db
from app.storage.index import (
    FrameQuery,
    QueryError,
    fts_expression,
    query_frames,
    resolve_object_type,
)
from app.timeutil import from_db, to_db


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def _add_frames(conn, n: int, t0: datetime, description: str = "person at gate") -> int:
    run_id = db.create_run(conn, "s", "S", "live", None)
    for i in range(n):
        db.insert_frame(
            conn,
            run_id,
            frame_id=i + 1,
            drone_id="d",
            t=t0 + timedelta(minutes=i),
            description=description,
            image_ref=None,
            source="sim",
            zone="gate",
            mentioned_zones=[],
            telemetry=None,
            late=False,
        )
    conn.commit()
    return run_id


def test_ec_db_06_migrations_are_idempotent(conn) -> None:
    assert db.migrate(conn) == []
    count = conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
    assert count == len(db.MIGRATIONS)


def test_migrations_apply_in_order_to_an_older_database(tmp_path, monkeypatch) -> None:
    """EC-DB-06: a database created by an older version gets the newer migrations."""
    all_migrations = list(db.MIGRATIONS)
    monkeypatch.setattr(db, "MIGRATIONS", all_migrations[:1])
    old = db.connect(tmp_path / "old.db")  # a "version 1" database
    monkeypatch.setattr(db, "MIGRATIONS", all_migrations)
    assert db.migrate(old) == [v for v, _ in all_migrations[1:]]
    assert db.migrate(old) == []
    old.close()


def test_file_database_uses_wal(tmp_path) -> None:
    c = db.connect(tmp_path / "x" / "agent.db")
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    c.close()


def test_time_format_round_trips_and_sorts_across_timezones() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    a = datetime(2026, 12, 16, 0, 1, tzinfo=ist)  # 18:31 UTC the day before
    b = datetime(2026, 12, 15, 19, 0, tzinfo=UTC)
    assert from_db(to_db(a)) == a
    assert to_db(a) < to_db(b)


@pytest.mark.parametrize(
    ("term", "expected"),
    [
        ("truck", ("vehicle.truck", False)),
        ("pickups", ("vehicle.truck", False)),
        ("lorry", ("vehicle.truck", False)),
        ("F150", ("vehicle.truck", False)),
        ("vehicle.truck", ("vehicle.truck", False)),
        ("vehicle", ("vehicle", True)),
        ("person", ("person", False)),
    ],
)
def test_ec_db_09_object_terms_resolve(lexicon: Lexicon, term: str, expected) -> None:
    assert resolve_object_type(term, lexicon) == expected


def test_unknown_object_type_is_a_query_error(lexicon: Lexicon) -> None:
    with pytest.raises(QueryError):
        resolve_object_type("spaceship", lexicon)


@pytest.mark.parametrize(
    "text", ['"hoodie', "hood*", "NEAR(a b)", "-gate", "a AND OR NOT", "x')--"]
)
def test_ec_db_02_fts_special_characters_are_safe(conn, lexicon, text: str) -> None:
    run_id = _add_frames(conn, 1, datetime(2026, 12, 15, tzinfo=UTC), "person in dark hoodie")
    query_frames(conn, FrameQuery(run_id=run_id, text=text), lexicon)  # must not raise


def test_quoted_words_still_match(conn, lexicon) -> None:
    run_id = _add_frames(conn, 1, datetime(2026, 12, 15, tzinfo=UTC), "person in dark hoodie")
    assert len(query_frames(conn, FrameQuery(run_id=run_id, text='"Hoodie"'), lexicon)) == 1


@pytest.mark.parametrize("text", ["  !!! ", "')--"])
def test_text_without_words_is_rejected(text: str) -> None:
    with pytest.raises(QueryError):
        fts_expression(text)


def test_ec_db_04_start_after_end(conn, lexicon) -> None:
    now = datetime(2026, 12, 15, tzinfo=UTC)
    with pytest.raises(QueryError):
        query_frames(conn, FrameQuery(start=now, end=now - timedelta(seconds=1)), lexicon)


def test_ec_db_05_pagination(conn, lexicon) -> None:
    run_id = _add_frames(conn, 7, datetime(2026, 12, 15, tzinfo=UTC))
    page1 = query_frames(conn, FrameQuery(run_id=run_id, limit=3), lexicon)
    page3 = query_frames(conn, FrameQuery(run_id=run_id, limit=3, offset=6), lexicon)
    assert [f.frame_id for f in page1] == [1, 2, 3]
    assert [f.frame_id for f in page3] == [7]
    for bad in (FrameQuery(limit=0), FrameQuery(limit=501), FrameQuery(offset=-1)):
        with pytest.raises(QueryError):
            query_frames(conn, bad, lexicon)
