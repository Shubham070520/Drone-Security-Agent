"""Property configuration: zones, thresholds, allow-list, schedules (architecture §9).

Invalid configuration fails fast at start-up with the offending zone or field (EC-ZONE-07).
"""

import re
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

UNKNOWN_ZONE = "unknown"
OUTSIDE_ZONE = "outside_property"
RESERVED_ZONE_IDS = {UNKNOWN_ZONE, OUTSIDE_ZONE}

Point = tuple[float, float]  # (lat, lon)


class ConfigError(ValueError):
    """Raised when the property configuration is unusable."""


def _orientation(a: Point, b: Point, c: Point) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _segments_cross(p1: Point, p2: Point, q1: Point, q2: Point) -> bool:
    """True if the segments properly intersect (touching at shared endpoints excluded)."""
    d1 = _orientation(q1, q2, p1)
    d2 = _orientation(q1, q2, p2)
    d3 = _orientation(p1, p2, q1)
    d4 = _orientation(p1, p2, q2)
    return (d1 * d2 < 0) and (d3 * d4 < 0)


def polygon_is_simple(polygon: list[Point]) -> bool:
    n = len(polygon)
    edges = [(polygon[i], polygon[(i + 1) % n]) for i in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue  # adjacent edges share a vertex
            if _segments_cross(*edges[i], *edges[j]):
                return False
    return True


class Zone(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    priority: int = 0
    aliases: tuple[str, ...] = ()
    polygon: tuple[Point, ...]

    @field_validator("id")
    @classmethod
    def _valid_id(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", value):
            raise ValueError("zone id must be lower_snake_case")
        if value in RESERVED_ZONE_IDS:
            raise ValueError(f"zone id '{value}' is reserved")
        return value

    @model_validator(mode="after")
    def _valid_polygon(self) -> "Zone":
        if len(self.polygon) < 3:
            raise ValueError(f"zone '{self.id}': polygon needs at least 3 points")
        if len(set(self.polygon)) != len(self.polygon):
            raise ValueError(f"zone '{self.id}': polygon has repeated points")
        if not polygon_is_simple(list(self.polygon)):
            raise ValueError(f"zone '{self.id}': polygon edges cross each other")
        return self


class NightWindow(BaseModel):
    start: time = time(22, 0)
    end: time = time(5, 0)

    @model_validator(mode="after")
    def _not_empty(self) -> "NightWindow":
        if self.start == self.end:
            raise ValueError("night window start and end must differ")
        return self


class Thresholds(BaseModel):
    visit_gap_s: float = Field(default=3600, gt=0)
    # A detection sharing no attribute with an entity (a bare "person") matches it only this soon.
    anonymous_match_s: float = Field(default=600, gt=0)
    max_gap_s: float = Field(default=45, gt=0)
    # While the drone is looking elsewhere, a dwell survives a gap up to this long (EC-DWELL-05).
    max_unobserved_s: float = Field(default=120, gt=0)
    loiter_s: float = Field(default=60, gt=0)
    sync_tolerance_s: float = Field(default=2.0, ge=0)
    reorder_buffer_s: float = Field(default=2.0, ge=0)
    night_window: NightWindow = NightWindow()


class AllowListEntry(BaseModel):
    label: str
    type: str
    colour: str | None = None
    make: str | None = None
    model: str | None = None
    plate: str | None = None
    role: str | None = None


class PropertyConfig(BaseModel):
    property_id: str
    name: str
    timezone: str = "UTC"
    day_boundary: time = time(0, 0)
    zones: tuple[Zone, ...]
    thresholds: Thresholds = Thresholds()
    allow_list: tuple[AllowListEntry, ...] = ()
    schedules: tuple[dict, ...] = ()
    # Object types routinely seen here. Anything else, seen for the first time in a run, is a
    # novelty trigger for the decision agent (architecture §4.5). A category ("vehicle") covers
    # all its types ("vehicle.van").
    known_types: tuple[str, ...] = (
        "person",
        "vehicle",
        "animal.dog",
        "animal.cat",
        "hazard",
        "object.package",
    )

    def is_known_type(self, type_: str) -> bool:
        return any(type_ == k or type_.startswith(k + ".") for k in self.known_types)

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone '{value}'") from exc
        return value

    @model_validator(mode="after")
    def _unique_zones(self) -> "PropertyConfig":
        if not self.zones:
            raise ValueError("at least one zone is required")
        ids = [z.id for z in self.zones]
        duplicates = {i for i in ids if ids.count(i) > 1}
        if duplicates:
            raise ValueError(f"duplicate zone ids: {sorted(duplicates)}")
        return self

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def zone_name(self, zone_id: str) -> str:
        for zone in self.zones:
            if zone.id == zone_id:
                return zone.name
        return zone_id

    def zone_aliases(self) -> dict[str, str]:
        """Phrase -> zone id, for spotting zones mentioned in frame text (EC-ZONE-06)."""
        aliases: dict[str, str] = {}
        for zone in self.zones:
            for phrase in (zone.name, zone.id.replace("_", " "), *zone.aliases):
                aliases[phrase.lower()] = zone.id
        return aliases


def load_property_config(path: Path) -> PropertyConfig:
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path}: cannot read property config: {exc}") from exc
    try:
        return PropertyConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"{path}: invalid property config:\n{exc}") from exc
