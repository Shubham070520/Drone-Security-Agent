"""Regression tests for the Phase 2 review findings (multi-drone, alert lifecycle, dwell)."""

import asyncio

import pytest

from app.ingest.scenario_loader import parse_scenario
from app.models import AlertStatus
from app.pipeline import RunResult, run_scenario
from app.storage import db

GATE = {"lat": 18.52035, "lon": 73.85665, "alt_m": 30, "battery_pct": 60, "gps_fix": "3D"}
BACK_DOOR = {**GATE, "lat": 18.5209, "lon": 73.85695}
GARAGE = {**GATE, "lat": 18.520775, "lon": 73.8567}


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def _run(conn, prop, lexicon, events: list[dict]) -> RunResult:
    scenario = parse_scenario({"id": "x", "base_date": "2026-12-15", "events": events}, prop.tz)
    assert scenario.rejected == []
    return asyncio.run(run_scenario(conn, scenario, prop, lexicon))


def _seen(t: str, text: str, tel: dict, drone: str = "dock-01") -> list[dict]:
    return [
        {"t": t, "drone_id": drone, "telemetry": tel},
        {"t": t, "drone_id": drone, "frame": text},
    ]


def test_issue1_one_drones_reading_never_clears_anothers_alert(conn, prop, lexicon) -> None:
    result = _run(
        conn,
        prop,
        lexicon,
        [
            {"t": "02:00:00", "drone_id": "dock-02", "telemetry": {**GATE, "battery_pct": 15}},
            {"t": "02:00:05", "drone_id": "dock-01", "telemetry": {**GATE, "battery_pct": 90}},
        ],
    )
    [battery] = result.alerts
    assert battery.drone_id == "dock-02" and battery.status == AlertStatus.OPEN


def test_issue1_telemetry_gap_is_per_drone(conn, prop, lexicon) -> None:
    events = []
    for minute in range(4):  # dock-02 keeps reporting; dock-01 sends frames with no telemetry
        t = f"02:0{minute}:00"
        events.append({"t": t, "drone_id": "dock-02", "telemetry": GATE})
        events.append({"t": t, "drone_id": "dock-01", "frame": "garden quiet"})
    result = _run(conn, prop, lexicon, events)
    [gap] = [a for a in result.alerts if a.rule_id == "R-TELEMETRY-GAP"]
    # dock-02's telemetry must not clear (or prevent) dock-01's gap alert.
    assert gap.drone_id == "dock-01" and gap.status != AlertStatus.RESOLVED


def test_issue2_zone_alerts_resolve_when_the_zone_is_seen_empty(conn, prop, lexicon) -> None:
    result = _run(
        conn,
        prop,
        lexicon,
        _seen("23:00:00", "person at the back door", BACK_DOOR)
        + _seen("23:02:00", "back door clear, nobody", BACK_DOOR),  # inside the 5-min cooldown
    )
    [alert] = result.alerts
    assert alert.status == AlertStatus.RESOLVED and alert.note == "no longer at back door"


def test_frames_only_pair_with_their_own_drones_telemetry(conn, prop, lexicon) -> None:
    """dock-02 over the garage must not lend its position to a dock-01 frame."""
    result = _run(
        conn,
        prop,
        lexicon,
        [
            {"t": "12:00:00", "drone_id": "dock-02", "telemetry": GARAGE},
            {"t": "12:00:00", "drone_id": "dock-01", "telemetry": GATE},
            {"t": "12:00:00", "drone_id": "dock-01", "frame": "red truck"},
        ],
    )
    zone = conn.execute("SELECT zone FROM frames WHERE run_id = ?", (result.run_id,)).fetchone()
    assert zone[0] == "gate"


def test_issue2_fire_is_not_resolved_by_a_frame_that_omits_it(conn, prop, lexicon) -> None:
    result = _run(
        conn,
        prop,
        lexicon,
        _seen("01:00:00", "fire in the garage", GARAGE)
        + _seen("01:02:00", "a ladder in the garage", GARAGE)
        + _seen("01:20:00", "garage quiet", GARAGE),
    )
    [fire] = [a for a in result.alerts if a.rule_id == "R-FIRE"]
    assert fire.resolved_t is not None
    assert fire.resolved_t.astimezone(prop.tz).strftime("%H:%M") == "01:20"  # expired, not 01:02
    assert fire.note == "no new evidence for 10 min"


def test_issue2_idle_alerts_expire(conn, prop, lexicon) -> None:
    result = _run(
        conn,
        prop,
        lexicon,
        _seen("23:00:00", "white van at the gate", GATE)
        + _seen("23:45:00", "dog at the gate", GATE),
    )
    [van] = [a for a in result.alerts if a.rule_id == "R-UNKNOWN-VEHICLE-NIGHT"]
    assert van.status == AlertStatus.RESOLVED and van.note == "no new evidence for 30 min"


def test_issue5_uncertain_sightings_do_not_start_dwell(conn, prop, lexicon) -> None:
    result = _run(
        conn,
        prop,
        lexicon,
        _seen("23:00:00", "possibly a person near the gate", GATE)
        + _seen("23:00:40", "possibly someone at the gate", GATE)
        + _seen("23:01:10", "person in red jacket at the gate", GATE),
    )
    assert [a.rule_id for a in result.alerts] == []  # dwell starts at 23:01:10, not 23:00


def test_issue4_man_then_woman_is_not_one_loiterer(conn, prop, lexicon) -> None:
    result = _run(
        conn,
        prop,
        lexicon,
        _seen("23:00:00", "a man at the gate", GATE)
        + _seen("23:00:30", "a woman at the gate", GATE)
        + _seen("23:00:50", "a woman at the gate", GATE),
    )
    assert result.alerts == []  # neither person stayed 60 s
