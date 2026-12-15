"""Resolve drone position to a named property zone (architecture §4.2, task 1.7).

Rules:
- Point on a polygon edge counts as inside (EC-ZONE-01).
- Overlapping zones: the higher `priority` wins, then config order (EC-ZONE-02).
- Position known but outside every zone -> `outside_property` (EC-ZONE-03).
- Geofence beats `zone_hint` when both exist (EC-ZONE-04).
- No GPS fix or no coordinates -> `zone_hint` if it names a known zone, else `unknown` (EC-ZONE-05).
"""

import logging

from app.models import TelemetryEvent
from app.property import OUTSIDE_ZONE, UNKNOWN_ZONE, Point, Zone

logger = logging.getLogger(__name__)

_EPS = 1e-12


def _on_segment(p: Point, a: Point, b: Point) -> bool:
    cross = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
    if abs(cross) > _EPS:
        return False
    return (
        min(a[0], b[0]) - _EPS <= p[0] <= max(a[0], b[0]) + _EPS
        and min(a[1], b[1]) - _EPS <= p[1] <= max(a[1], b[1]) + _EPS
    )


def point_in_polygon(point: Point, polygon: tuple[Point, ...]) -> bool:
    n = len(polygon)
    for i in range(n):
        if _on_segment(point, polygon[i], polygon[(i + 1) % n]):
            return True
    x, y = point
    inside = False
    for i in range(n):
        (x1, y1), (x2, y2) = polygon[i], polygon[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            x_cross = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < x_cross:
                inside = not inside
    return inside


class ZoneResolver:
    def __init__(self, zones: tuple[Zone, ...]) -> None:
        # Stable sort keeps config order among equal priorities.
        self._ordered = sorted(zones, key=lambda z: -z.priority)
        self._ids = {z.id for z in zones}

    def resolve(self, telemetry: TelemetryEvent | None) -> str:
        if telemetry is None:
            return UNKNOWN_ZONE
        hint = telemetry.zone_hint if telemetry.zone_hint in self._ids else None
        if telemetry.has_position:
            point = (telemetry.lat, telemetry.lon)  # type: ignore[arg-type]
            for zone in self._ordered:
                if point_in_polygon(point, zone.polygon):
                    if hint and hint != zone.id:
                        logger.debug("zone_hint %s disagrees with geofence %s", hint, zone.id)
                    return zone.id
            return OUTSIDE_ZONE
        return hint or UNKNOWN_ZONE
