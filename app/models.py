"""Shared data contracts (architecture §4.1 input, §4.4 rule hits, §4.5 decisions, §4.6 alerts)."""

import math
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.timeutil import require_aware

# ---------------------------------------------------------------------------
# Input contract: both the simulator and the (optional) video adapter produce these.
# ---------------------------------------------------------------------------


class _Event(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    drone_id: str = Field(min_length=1)
    t: datetime

    @field_validator("t")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return require_aware(value)


class FrameEvent(_Event):
    kind: Literal["frame"] = "frame"
    frame_id: int = Field(ge=0)
    description: str = ""
    image_ref: str | None = None
    source: Literal["sim", "video"] = "sim"


# Valid ranges; values outside them are nulled and listed in `invalid_fields` (EC-IN-15).
TELEMETRY_RANGES: dict[str, tuple[float, float]] = {
    "lat": (-90.0, 90.0),
    "lon": (-180.0, 180.0),
    "alt_m": (0.0, 2000.0),
    "heading_deg": (0.0, 360.0),
    "battery_pct": (0.0, 100.0),
}
GPS_FIXES = ("none", "2D", "3D")


class TelemetryEvent(_Event):
    kind: Literal["telemetry"] = "telemetry"
    lat: float | None = None
    lon: float | None = None
    alt_m: float | None = None
    heading_deg: float | None = None
    battery_pct: float | None = None
    gps_fix: Literal["none", "2D", "3D"] | None = None
    zone_hint: str | None = None
    invalid_fields: tuple[str, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _null_invalid_values(cls, data: Any) -> Any:
        """Keep the record but drop impossible values, so rules never fire on them."""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        invalid = list(data.get("invalid_fields") or ())
        for name, (low, high) in TELEMETRY_RANGES.items():
            value = data.get(name)
            if value is None:
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                number = math.nan
            if math.isnan(number) or not low <= number <= high:
                invalid.append(name)
                data[name] = None
            else:
                data[name] = number
        fix = data.get("gps_fix")
        if fix is not None:
            normalised = str(fix).strip().upper().replace("NONE", "none")
            if normalised in GPS_FIXES:
                data["gps_fix"] = normalised
            else:
                invalid.append("gps_fix")
                data["gps_fix"] = None
        data["invalid_fields"] = tuple(invalid)
        return data

    @property
    def has_position(self) -> bool:
        return self.lat is not None and self.lon is not None and self.gps_fix != "none"


# ---------------------------------------------------------------------------
# Perception output
# ---------------------------------------------------------------------------

_PLURAL_NOUNS = {"person": "people"}


class Detection(BaseModel):
    """One object (or group of identical objects) found in a frame description."""

    model_config = ConfigDict(frozen=True)

    type: str  # canonical, e.g. "person", "vehicle.truck", "animal.dog", "unknown"
    colour: str | None = None
    make: str | None = None
    model: str | None = None
    plate: str | None = None
    plate_partial: bool = False
    clothing: tuple[str, ...] = ()
    gender: Literal["male", "female"] | None = None  # from "man"/"woman" etc.; only to tell apart
    action: str | None = None
    count: int = Field(default=1, ge=1)
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)
    text: str = ""  # the words this detection came from

    @property
    def category(self) -> str:
        return self.type.split(".")[0]

    @property
    def noun(self) -> str:
        return self.type.split(".")[-1] if self.type != "unknown" else "unidentified object"

    def label(self) -> str:
        """Human label for log lines, e.g. 'Blue Ford F150', 'Person in dark hoodie'."""
        if self.model or self.make:
            parts = [self.colour, self.make, self.model or self.noun]
        else:
            parts = [self.colour, self.noun]
        base = " ".join(p for p in parts if p)
        if self.count > 1:
            noun = _PLURAL_NOUNS.get(self.noun, f"{self.noun}s")
            base = " ".join(p for p in [str(self.count), self.colour, noun] if p)
        if self.clothing:
            base += " in " + " and ".join(self.clothing)
        return base[:1].upper() + base[1:]


# ---------------------------------------------------------------------------
# Reasoning contracts (filled in by Phases 2 and 4)
# ---------------------------------------------------------------------------


class Severity(StrEnum):
    INFO = "INFO"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"

    @property
    def rank(self) -> int:
        return list(Severity).index(self)

    @classmethod
    def highest(cls, *values: "Severity") -> "Severity":
        return max(values, key=lambda s: s.rank)


class RuleHit(BaseModel):
    model_config = ConfigDict(frozen=True)

    rule_id: str
    severity: Severity
    hard: bool
    entity_id: str | None = None
    zone: str | None = None
    drone_id: str | None = None  # set for drone-safety rules, so drones never share alerts
    t: datetime
    evidence_frame_ids: tuple[int, ...] = ()
    template_message: str


class Decision(BaseModel):
    """Validated output of the decision agent. Extra fields are ignored (EC-AGENT-11)."""

    model_config = ConfigDict(extra="ignore")

    action: Literal["raise", "update_existing", "downgrade", "suppress"]
    severity: Severity
    message: str
    rationale: str
    recommendation: str
    evidence_frame_ids: list[int] = Field(default_factory=list)
    related_alert_id: int | None = None


class AlertStatus(StrEnum):
    OPEN = "open"
    UPDATED = "updated"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"


class Alert(BaseModel):
    alert_id: int | None = None
    rule_id: str
    severity: Severity
    status: AlertStatus = AlertStatus.OPEN
    hard: bool
    entity_id: str | None = None
    zone: str | None = None
    drone_id: str | None = None
    first_t: datetime
    last_t: datetime
    message: str
    rationale: str | None = None
    recommendation: str | None = None
    evidence_frame_ids: list[int] = Field(default_factory=list)
    resolved_t: datetime | None = None
    note: str | None = None  # e.g. why it resolved, or that a guardrail blocked a decision
    updates: int = 0
