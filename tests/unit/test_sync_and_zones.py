from datetime import datetime

import pytest

from app.models import TelemetryEvent
from app.perception.sync import SyncedFrame, Synchroniser
from app.perception.zones import ZoneResolver, point_in_polygon
from app.property import PropertyConfig
from tests.conftest import frame_at, tel_at


def _run(events, tol: float = 2, buffer: float = 2):
    sync = Synchroniser(tol, buffer)
    out = []
    for e in events:
        out += sync.push(e)
    out += sync.flush()
    return out


def _frames(out) -> list[SyncedFrame]:
    return [o for o in out if isinstance(o, SyncedFrame)]


def test_ec_sync_01_tolerance_boundary_is_inclusive(t0: datetime) -> None:
    [synced] = _frames(_run([frame_at(t0, 0), tel_at(t0, 2, battery_pct=50)]))
    assert synced.telemetry is not None and synced.telemetry.battery_pct == 50


def test_ec_sync_02_equidistant_picks_earlier(t0: datetime) -> None:
    out = _run([tel_at(t0, 0, battery_pct=1), frame_at(t0, 1), tel_at(t0, 2, battery_pct=2)])
    assert _frames(out)[0].telemetry.battery_pct == 1


def test_ec_sync_03_no_telemetry_in_range(t0: datetime) -> None:
    [synced] = _frames(_run([tel_at(t0, 0), frame_at(t0, 3)]))
    assert synced.telemetry_missing


def test_ec_sync_04_out_of_order_within_buffer_is_reordered(t0: datetime) -> None:
    out = _run([frame_at(t0, 5), tel_at(t0, 4, battery_pct=9)])
    assert isinstance(out[0], TelemetryEvent)
    [synced] = _frames(out)
    assert synced.telemetry.battery_pct == 9 and not synced.late


def test_ec_sync_05_late_event_is_flagged_and_still_paired(t0: datetime) -> None:
    sync = Synchroniser(2, 2)
    for e in (tel_at(t0, 0), tel_at(t0, 4, battery_pct=7), tel_at(t0, 20)):
        sync.push(e)
    [late] = sync.push(frame_at(t0, 3))
    assert isinstance(late, SyncedFrame) and late.late
    assert late.telemetry.battery_pct == 7


def test_nearest_sample_wins_and_telemetry_passes_through(t0: datetime) -> None:
    out = _run([tel_at(t0, 0, battery_pct=1), tel_at(t0, 1.5, battery_pct=2), frame_at(t0, 1)])
    assert len([o for o in out if isinstance(o, TelemetryEvent)]) == 2
    assert _frames(out)[0].telemetry.battery_pct == 2


# -- zones --------------------------------------------------------------------

CENTROIDS = {
    "gate": (18.52035, 73.85665),
    "driveway": (18.52055, 73.8567),
    "garage": (18.520775, 73.8567),
    "back_door": (18.5209, 73.85695),
    "garden": (18.520625, 73.85695),
    "perimeter_north": (18.5210, 73.85685),
}


@pytest.fixture
def resolver(prop: PropertyConfig) -> ZoneResolver:
    return ZoneResolver(prop.zones)


def _tel(t0: datetime, lat=None, lon=None, **kw) -> TelemetryEvent:
    return tel_at(t0, 0, lat=lat, lon=lon, **kw)


@pytest.mark.parametrize(("zone", "point"), CENTROIDS.items())
def test_zone_centroids_resolve(resolver: ZoneResolver, t0, zone: str, point) -> None:
    assert resolver.resolve(_tel(t0, *point, gps_fix="3D")) == zone


def test_ec_zone_01_edge_counts_as_inside() -> None:
    square = ((0.0, 0.0), (0.0, 1.0), (1.0, 1.0), (1.0, 0.0))
    assert point_in_polygon((0.0, 0.5), square)
    assert point_in_polygon((1.0, 1.0), square)
    assert not point_in_polygon((1.0001, 0.5), square)


def test_ec_zone_02_overlap_goes_to_higher_priority(resolver: ZoneResolver, t0) -> None:
    # On the shared edge of gate (priority 20) and driveway (priority 10).
    assert resolver.resolve(_tel(t0, 18.52040, 73.85665)) == "gate"


def test_ec_zone_03_outside_every_zone(resolver: ZoneResolver, t0) -> None:
    assert resolver.resolve(_tel(t0, 18.5300, 73.8600)) == "outside_property"


def test_ec_zone_04_geofence_beats_hint(resolver: ZoneResolver, t0) -> None:
    assert resolver.resolve(_tel(t0, *CENTROIDS["garage"], zone_hint="gate")) == "garage"


def test_ec_zone_05_no_fix_uses_hint_or_unknown(resolver: ZoneResolver, t0) -> None:
    assert (
        resolver.resolve(_tel(t0, *CENTROIDS["garage"], gps_fix="none", zone_hint="gate")) == "gate"
    )
    assert resolver.resolve(_tel(t0, zone_hint="gate")) == "gate"
    assert resolver.resolve(_tel(t0, zone_hint="moon")) == "unknown"
    assert resolver.resolve(None) == "unknown"
