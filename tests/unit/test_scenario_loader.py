from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
import yaml

from app.ingest.scenario_loader import ScenarioError, load_scenario, parse_scenario
from app.models import FrameEvent, TelemetryEvent
from tests.conftest import BUNDLED_SCENARIOS, SCENARIOS

TZ = ZoneInfo("Asia/Kolkata")


def _scenario(events: list, **extra: object):
    return parse_scenario({"id": "s", "base_date": "2026-12-15", "events": events, **extra}, TZ)


@pytest.mark.parametrize("name", BUNDLED_SCENARIOS)
def test_bundled_scenarios_load_cleanly_and_sorted(name: str) -> None:
    scenario = load_scenario(SCENARIOS / f"{name}.yaml", TZ)
    assert scenario.rejected == []
    assert scenario.frames
    times = [e.t for e in scenario.events]
    assert times == sorted(times)


def test_ec_in_01_empty_file(tmp_path) -> None:
    path = tmp_path / "empty.yaml"
    path.write_text("", encoding="utf-8")
    with pytest.raises(ScenarioError, match="empty"):
        load_scenario(path, TZ)


def test_ec_in_02_malformed_yaml_reports_line(tmp_path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text("id: x\nevents: [\n  - {t: 1\n", encoding="utf-8")
    with pytest.raises(ScenarioError, match="line"):
        load_scenario(path, TZ)


def test_ec_time_02_base_date_is_required() -> None:
    with pytest.raises(ScenarioError, match="base_date"):
        parse_scenario({"id": "s", "events": [{"t": "10:00", "frame": "x"}]}, TZ)


def test_ec_in_03_bad_records_rejected_rest_kept() -> None:
    s = _scenario(
        [
            {"frame": "no time"},
            {"t": "10:00", "frame": {"image_ref": "x.jpg"}},  # no description
            {"t": "10:00", "frame": "ok", "telemetry": {}},  # both kinds
            {"t": "10:01", "frame": "person at gate"},
            "not a mapping",
        ]
    )
    assert [r.index for r in s.rejected] == [0, 1, 2, 4]
    assert len(s.frames) == 1


def test_ec_in_04_unknown_fields_ignored() -> None:
    s = _scenario([{"t": "10:00", "frame": {"description": "x", "weather": "rain"}}])
    assert s.rejected == [] and s.frames[0].description == "x"


def test_ec_in_05_naive_times_use_timezone_and_day_offset() -> None:
    s = _scenario([{"t": "00:01:00", "day": 1, "frame": "x"}])
    assert s.frames[0].t == datetime(2026, 12, 16, 0, 1, tzinfo=TZ)


def test_explicit_iso_timestamp_and_unquoted_yaml_time() -> None:
    data = yaml.safe_load(
        "id: s\nbase_date: 2026-12-15\nevents:\n"
        "  - {t: 23:58:00, frame: a}\n"  # YAML 1.1 reads this as base-60 seconds
        "  - {t: '2026-12-15T23:59:00+00:00', frame: b}\n"
    )
    s = parse_scenario(data, TZ)
    assert s.rejected == []
    assert s.frames[0].t == datetime(2026, 12, 15, 23, 58, tzinfo=TZ)
    assert s.frames[1].t.utcoffset().total_seconds() == 0


def test_ec_in_06_invalid_time_rejected() -> None:
    s = _scenario([{"t": "25:99", "frame": "x"}, {"t": "10:00", "day": -1, "frame": "y"}])
    assert len(s.rejected) == 2


def test_ec_in_07_duplicate_frame_id_rejected() -> None:
    s = _scenario(
        [
            {"t": "10:00", "frame": {"frame_id": 5, "description": "a"}},
            {"t": "10:01", "frame": {"frame_id": 5, "description": "b"}},
            {"t": "10:02", "frame": "auto id"},
        ]
    )
    assert [f.description for f in s.frames] == ["a", "auto id"]
    assert "duplicate" in s.rejected[0].reason
    assert s.frames[1].frame_id != 5


def test_ec_in_08_09_sorted_by_time_ties_keep_file_order() -> None:
    s = _scenario(
        [
            {"t": "10:05", "frame": "late"},
            {"t": "10:00", "telemetry": {"battery_pct": 50}},
            {"t": "10:00", "frame": "first"},
        ]
    )
    kinds = [(type(e).__name__, getattr(e, "description", None)) for e in s.events]
    assert kinds == [
        ("TelemetryEvent", None),
        ("FrameEvent", "first"),
        ("FrameEvent", "late"),
    ]


def test_ec_in_10_13_14_empty_description_and_single_kind_scenarios() -> None:
    frames_only = _scenario([{"t": "10:00", "frame": "   "}])
    assert isinstance(frames_only.events[0], FrameEvent)
    tel_only = _scenario([{"t": "10:00", "telemetry": {"battery_pct": 40}}])
    assert isinstance(tel_only.events[0], TelemetryEvent) and tel_only.frames == []


def test_ec_in_16_other_drone_ids_kept() -> None:
    s = _scenario([{"t": "10:00", "drone_id": "dock-02", "frame": "x"}], drone_id="dock-01")
    assert s.frames[0].drone_id == "dock-02"


def test_events_must_be_non_empty_list() -> None:
    with pytest.raises(ScenarioError):
        _scenario([])
