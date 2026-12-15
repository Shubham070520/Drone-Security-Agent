"""Golden tests: whole Phase 1 pipeline on the bundled scenarios (no LLM)."""

import asyncio
from datetime import datetime

import pytest

from app import run as cli
from app.ingest.bus import EventBus
from app.ingest.clock import ReplayController
from app.ingest.scenario_loader import load_scenario, parse_scenario
from app.perception.parser_rules import Lexicon
from app.pipeline import RunResult, run_scenario
from app.property import PropertyConfig
from app.storage import db
from app.storage.events import run_log
from app.storage.index import FrameQuery, query_frames
from tests.conftest import BUNDLED_SCENARIOS, SCENARIOS


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def _run(conn, prop: PropertyConfig, lexicon: Lexicon, name: str, **kw) -> RunResult:
    scenario = load_scenario(SCENARIOS / f"{name}.yaml", prop.tz)
    return asyncio.run(run_scenario(conn, scenario, prop, lexicon, **kw))


def _local(prop: PropertyConfig, *args: int) -> datetime:
    return datetime(*args, tzinfo=prop.tz)


@pytest.mark.parametrize("name", BUNDLED_SCENARIOS)
def test_every_bundled_scenario_fills_the_index(conn, prop, lexicon, name: str) -> None:
    scenario = load_scenario(SCENARIOS / f"{name}.yaml", prop.tz)
    result = _run(conn, prop, lexicon, name)
    assert result.status == "completed" and result.rejected == 0
    assert result.frames == len(scenario.frames)
    assert result.telemetry == len(scenario.telemetry)
    stored = conn.execute("SELECT COUNT(*) FROM frames WHERE run_id = ?", (result.run_id,))
    assert stored.fetchone()[0] == result.frames
    assert sorted(run_log(conn, result.run_id)) == sorted(result.log)


def test_truck_logged_correctly(conn, prop, lexicon) -> None:
    result = _run(conn, prop, lexicon, "normal_day")
    assert "Red truck unloading at main gate, 10:15." in result.log
    for term in ("truck", "pickup", "lorry"):
        frames = query_frames(conn, FrameQuery(run_id=result.run_id, object_type=term), lexicon)
        # The resident's F150 is a pickup truck too, so it is included.
        assert all(any(d.type == "vehicle.truck" for d in f.detections) for f in frames)
        [red] = [f for f in frames if any(d.label == "Red truck" for d in f.detections)]
        assert red.zone == "gate"
        assert red.t == _local(prop, 2026, 12, 15, 10, 15)
        assert len(frames) == 5  # red truck + 4 F150 sightings


def test_pdf_example_log_line(conn, prop, lexicon) -> None:
    result = _run(conn, prop, lexicon, "normal_day")
    assert "Blue Ford F150 spotted at garage, 12:00." in result.log


def test_frames_between_midnight_and_one(conn, prop, lexicon) -> None:
    result = _run(conn, prop, lexicon, "night_intrusion")
    frames = query_frames(
        conn,
        FrameQuery(
            run_id=result.run_id,
            start=_local(prop, 2026, 12, 16, 0, 0),
            end=_local(prop, 2026, 12, 16, 1, 0),
        ),
        lexicon,
    )
    local_times = [f.t.astimezone(prop.tz).strftime("%H:%M:%S") for f in frames]
    # 00:00:00 is inside the window (EC-TIME-01: midnight belongs to the new day).
    assert local_times == [
        "00:00:00",
        "00:00:30",
        "00:01:00",
        "00:01:30",
        "00:03:00",
        "00:04:00",
        "00:10:00",
        "00:45:00",
    ]


def test_everything_at_the_gate_tonight(conn, prop, lexicon) -> None:
    result = _run(conn, prop, lexicon, "night_intrusion")
    frames = query_frames(
        conn,
        FrameQuery(
            run_id=result.run_id,
            zone="gate",
            start=_local(prop, 2026, 12, 15, 22, 0),
            end=_local(prop, 2026, 12, 16, 5, 0),
        ),
        lexicon,
    )
    assert len(frames) == 5  # 00:00, 00:00:30, 00:01, 00:01:30, and "gate clear" at 00:10


def test_anyone_in_a_hoodie(conn, prop, lexicon) -> None:
    result = _run(conn, prop, lexicon, "night_intrusion")
    frames = query_frames(conn, FrameQuery(run_id=result.run_id, text="hoodie"), lexicon)
    assert len(frames) == 8
    people = query_frames(
        conn, FrameQuery(run_id=result.run_id, text="hoodie", object_type="person"), lexicon
    )
    assert len(people) == 8


def test_negated_and_depicted_frames_have_no_detections(conn, prop, lexicon) -> None:
    result = _run(conn, prop, lexicon, "night_intrusion")
    for text in ("poster", "nobody", "empty"):
        [frame] = query_frames(conn, FrameQuery(run_id=result.run_id, text=text), lexicon)
        assert frame.detections == []


def test_degraded_telemetry_is_handled(conn, prop, lexicon) -> None:
    result = _run(conn, prop, lexicon, "drone_low_battery")
    rows = conn.execute(
        "SELECT t, zone, telemetry_missing FROM frames WHERE run_id = ? ORDER BY t",
        (result.run_id,),
    ).fetchall()
    missing = [r["t"] for r in rows if r["telemetry_missing"]]
    assert len(missing) == 2  # EC-SYNC-03: the 02:17 telemetry gap
    zones = [r["zone"] for r in rows]
    assert "garage" in zones  # EC-ZONE-05: no GPS fix -> zone_hint
    assert zones[-1] == "outside_property"  # EC-ZONE-03
    invalid = conn.execute(
        "SELECT invalid_fields FROM telemetry WHERE run_id = ? AND invalid_fields != '[]'",
        (result.run_id,),
    ).fetchall()
    assert len(invalid) == 1 and "battery_pct" in invalid[0][0]  # EC-IN-15


class _FakeSleep:
    async def __call__(self, seconds: float) -> None:
        await asyncio.sleep(0)


def test_ec_clk_01_speed_does_not_change_results(conn, prop, lexicon) -> None:
    instant = _run(conn, prop, lexicon, "normal_day")
    fast = _run(
        conn, prop, lexicon, "normal_day", controller=ReplayController(600, sleep=_FakeSleep())
    )
    assert instant.log == fast.log
    assert (instant.frames, instant.detections) == (fast.frames, fast.detections)


def test_ec_clk_04_stopped_run_is_recorded(conn, prop, lexicon) -> None:
    scenario = load_scenario(SCENARIOS / "normal_day.yaml", prop.tz)
    controller = ReplayController(None)
    emitted = 0
    original = controller.replay

    async def replay_and_stop(events, emit):
        def wrapped(e):
            nonlocal emitted
            emitted += 1
            if emitted == 4:
                controller.stop()
            return emit(e)

        return await original(events, wrapped)

    controller.replay = replay_and_stop  # type: ignore[method-assign]
    result = asyncio.run(run_scenario(conn, scenario, prop, lexicon, controller=controller))
    assert result.status == "stopped"
    status = conn.execute("SELECT status FROM runs WHERE run_id = ?", (result.run_id,)).fetchone()
    assert status[0] == "stopped"


def test_ec_clk_06_runs_are_isolated(conn, prop, lexicon) -> None:
    first = _run(conn, prop, lexicon, "normal_day")
    second = _run(conn, prop, lexicon, "normal_day")
    assert first.run_id != second.run_id
    for run in (first, second):
        frames = query_frames(conn, FrameQuery(run_id=run.run_id, limit=500), lexicon)
        assert len(frames) == run.frames


def test_ec_in_03_rejected_records_are_stored_and_rest_runs(conn, prop, lexicon) -> None:
    scenario = parse_scenario(
        {
            "id": "bad",
            "base_date": "2026-12-15",
            "events": [{"t": "25:00", "frame": "x"}, {"t": "10:00", "frame": "red truck at gate"}],
        },
        prop.tz,
    )
    result = asyncio.run(run_scenario(conn, scenario, prop, lexicon))
    assert result.rejected == 1 and result.frames == 1
    reason = conn.execute("SELECT reason FROM rejected_records WHERE run_id = ?", (result.run_id,))
    assert "invalid time" in reason.fetchone()[0]


def test_bus_receives_frames_and_log_lines(conn, prop, lexicon) -> None:
    bus = EventBus(maxsize=1000)
    sub = bus.subscribe()
    _run(conn, prop, lexicon, "normal_day", bus=bus)
    topics = set()
    while not sub.queue.empty():
        topics.add(sub.queue.get_nowait().topic)
    assert topics == {"frame", "telemetry", "log", "alert"}


def test_cli_prints_the_log(tmp_path, capsys) -> None:
    code = cli.main([str(SCENARIOS / "normal_day.yaml"), "--db", str(tmp_path / "cli.db")])
    out = capsys.readouterr().out
    assert code == 0
    assert "Blue Ford F150 spotted at garage, 12:00." in out
    assert (tmp_path / "cli.db").exists()


def test_cli_reports_bad_scenario(tmp_path, capsys) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("", encoding="utf-8")
    assert cli.main([str(bad), "--db", str(tmp_path / "cli.db")]) == 2
    assert "empty" in capsys.readouterr().err
