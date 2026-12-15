import math
from datetime import datetime

import pytest
import yaml
from pydantic import ValidationError

from app.models import Detection, FrameEvent, TelemetryEvent
from app.property import ConfigError, PropertyConfig, load_property_config

T = datetime.fromisoformat("2026-12-15T10:00:00+05:30")


def test_ec_in_15_invalid_telemetry_values_are_nulled_and_flagged() -> None:
    tel = TelemetryEvent(
        drone_id="d", t=T, battery_pct=150, alt_m=-5, lat=200, lon=math.nan, gps_fix="4D"
    )
    assert (tel.battery_pct, tel.alt_m, tel.lat, tel.lon, tel.gps_fix) == (None,) * 5
    assert set(tel.invalid_fields) == {"battery_pct", "alt_m", "lat", "lon", "gps_fix"}
    assert not tel.has_position


def test_valid_telemetry_kept_and_gps_fix_normalised() -> None:
    tel = TelemetryEvent(drone_id="d", t=T, battery_pct="63", lat=18.5, lon=73.8, gps_fix="3d")
    assert tel.battery_pct == 63.0
    assert tel.gps_fix == "3D"
    assert tel.invalid_fields == ()
    assert tel.has_position


def test_no_fix_means_no_position() -> None:
    assert not TelemetryEvent(drone_id="d", t=T, lat=18.5, lon=73.8, gps_fix="none").has_position


def test_naive_timestamps_are_rejected() -> None:
    with pytest.raises(ValidationError):
        FrameEvent(drone_id="d", t=datetime(2026, 12, 15, 10), frame_id=1)


@pytest.mark.parametrize(
    ("detection", "label"),
    [
        (
            Detection(type="vehicle.truck", colour="blue", make="Ford", model="F150"),
            "Blue Ford F150",
        ),
        (Detection(type="vehicle.truck", colour="red"), "Red truck"),
        (Detection(type="person", clothing=("dark hoodie",)), "Person in dark hoodie"),
        (Detection(type="person", count=2), "2 people"),
        (Detection(type="unknown"), "Unidentified object"),
    ],
)
def test_detection_labels(detection: Detection, label: str) -> None:
    assert detection.label() == label


# -- property config (EC-ZONE-07 and friends) ---------------------------------


def _config(**overrides: object) -> dict:
    base: dict = {
        "property_id": "p",
        "name": "P",
        "timezone": "Asia/Kolkata",
        "zones": [{"id": "gate", "name": "gate", "polygon": [[0, 0], [0, 1], [1, 1], [1, 0]]}],
    }
    base.update(overrides)
    return base


def test_bundled_property_config_loads(prop: PropertyConfig) -> None:
    assert {z.id for z in prop.zones} >= {"gate", "garage", "driveway", "back_door"}
    assert prop.zone_name("gate") == "main gate"
    assert prop.zone_aliases()["north fence"] == "perimeter_north"


@pytest.mark.parametrize(
    "zones",
    [
        [{"id": "gate", "name": "g", "polygon": [[0, 0], [0, 1]]}],  # too few points
        [{"id": "gate", "name": "g", "polygon": [[0, 0], [1, 1], [0, 1], [1, 0]]}],  # bow-tie
        [{"id": "gate", "name": "g", "polygon": [[0, 0], [0, 1], [0, 1], [1, 0]]}],  # repeated
        [{"id": "unknown", "name": "u", "polygon": [[0, 0], [0, 1], [1, 1]]}],  # reserved id
        [
            {"id": "gate", "name": "a", "polygon": [[0, 0], [0, 1], [1, 1]]},
            {"id": "gate", "name": "b", "polygon": [[2, 2], [2, 3], [3, 3]]},
        ],  # duplicate id
    ],
)
def test_ec_zone_07_invalid_zones_fail_fast(zones: list, tmp_path) -> None:
    path = tmp_path / "property.yaml"
    path.write_text(yaml.safe_dump(_config(zones=zones)), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_property_config(path)


def test_unknown_timezone_and_empty_night_window_fail(tmp_path) -> None:
    for bad in (
        _config(timezone="Mars/Olympus"),
        _config(thresholds={"night_window": {"start": "22:00", "end": "22:00"}}),
    ):
        path = tmp_path / "property.yaml"
        path.write_text(yaml.safe_dump(bad), encoding="utf-8")
        with pytest.raises(ConfigError):
            load_property_config(path)
