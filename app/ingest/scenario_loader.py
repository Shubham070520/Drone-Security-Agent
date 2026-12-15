"""Load and validate scenario files into frame/telemetry events (architecture §4.1, task 1.2).

Scenario format (YAML)::

    id: night_intrusion
    title: Night intrusion at the main gate
    drone_id: dock-01
    base_date: 2026-12-15          # required: times without a date are on this day (EC-TIME-02)
    timezone: Asia/Kolkata         # optional; defaults to the property's timezone
    events:
      - t: "23:58:00"              # HH:MM[:SS] on base_date (+ `day`), or a full ISO time
        telemetry: {lat: 18.5204, lon: 73.8567, alt_m: 40, battery_pct: 63, gps_fix: 3D}
      - t: "00:01:00"
        day: 1                     # next calendar day
        frame: "person in dark hoodie standing by main gate"
      - t: "00:02:00"
        day: 1
        frame: {frame_id: 900, description: "...", image_ref: "clips/x.jpg"}

Bad records are rejected with a reason and the rest of the scenario still runs (EC-IN-03).
Events are sorted by time; equal times keep file order (EC-IN-08, EC-IN-09).
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import ValidationError

from app.models import FrameEvent, TelemetryEvent

Event = FrameEvent | TelemetryEvent


class ScenarioError(ValueError):
    """The scenario as a whole cannot be used."""


@dataclass(frozen=True)
class RejectedRecord:
    index: int
    reason: str
    raw: Any


@dataclass
class Scenario:
    id: str
    title: str
    description: str
    drone_id: str
    base_date: date
    tz: tzinfo
    events: list[Event]
    rejected: list[RejectedRecord] = field(default_factory=list)

    @property
    def frames(self) -> list[FrameEvent]:
        return [e for e in self.events if isinstance(e, FrameEvent)]

    @property
    def telemetry(self) -> list[TelemetryEvent]:
        return [e for e in self.events if isinstance(e, TelemetryEvent)]


def load_scenario(path: Path | str, default_tz: tzinfo) -> Scenario:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ScenarioError(f"{path}: cannot read scenario: {exc}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark is not None else ""
        raise ScenarioError(f"{path}: invalid YAML{where}: {exc}") from exc
    return parse_scenario(data, default_tz, source=str(path))


def parse_scenario(data: Any, default_tz: tzinfo, source: str = "<scenario>") -> Scenario:
    if data is None:
        raise ScenarioError(f"{source}: scenario file is empty")
    if not isinstance(data, dict):
        raise ScenarioError(f"{source}: top level must be a mapping")
    for key in ("id", "base_date", "events"):
        if key not in data:
            raise ScenarioError(f"{source}: missing required field '{key}'")
    base_date = _parse_date(data["base_date"], source)
    tz = _parse_tz(data.get("timezone"), default_tz, source)
    raw_events = data["events"]
    if not isinstance(raw_events, list) or not raw_events:
        raise ScenarioError(f"{source}: 'events' must be a non-empty list")

    drone_id = str(data.get("drone_id") or "dock-01")
    events: list[Event] = []
    rejected: list[RejectedRecord] = []
    used_ids: set[int] = set()
    next_auto_id = 1

    for index, raw in enumerate(raw_events):
        try:
            if not isinstance(raw, dict):
                raise ValueError("record must be a mapping")
            has_frame, has_tel = "frame" in raw, "telemetry" in raw
            if has_frame == has_tel:
                raise ValueError("record needs exactly one of 'frame' or 'telemetry'")
            if "t" not in raw:
                raise ValueError("missing 't'")
            t = _parse_time(raw["t"], raw.get("day", 0), base_date, tz)
            record_drone = str(raw.get("drone_id") or drone_id)

            if has_frame:
                body = raw["frame"]
                if isinstance(body, str):
                    body = {"description": body}
                if not isinstance(body, dict):
                    raise ValueError("'frame' must be a string or a mapping")
                body = dict(body)
                if "description" not in body:
                    raise ValueError("frame needs a 'description'")
                if body.get("frame_id") is None:
                    while next_auto_id in used_ids:
                        next_auto_id += 1
                    body["frame_id"] = next_auto_id
                frame = FrameEvent(drone_id=record_drone, t=t, **body)
                if frame.frame_id in used_ids:
                    raise ValueError(f"duplicate frame_id {frame.frame_id}")
                used_ids.add(frame.frame_id)
                events.append(frame)
            else:
                body = raw["telemetry"]
                if not isinstance(body, dict):
                    raise ValueError("'telemetry' must be a mapping")
                events.append(TelemetryEvent(drone_id=record_drone, t=t, **body))
        except ValidationError as exc:
            rejected.append(RejectedRecord(index, _summarise(exc), raw))
        except (ValueError, TypeError) as exc:
            rejected.append(RejectedRecord(index, str(exc), raw))

    events.sort(key=lambda e: e.t)  # stable: equal times keep file order
    return Scenario(
        id=str(data["id"]),
        title=str(data.get("title") or data["id"]),
        description=str(data.get("description") or ""),
        drone_id=drone_id,
        base_date=base_date,
        tz=tz,
        events=events,
        rejected=rejected,
    )


def _parse_date(value: Any, source: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ScenarioError(f"{source}: invalid base_date '{value}'") from exc


def _parse_tz(value: Any, default: tzinfo, source: str) -> tzinfo:
    if value is None:
        return default
    try:
        return ZoneInfo(str(value))
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ScenarioError(f"{source}: unknown timezone '{value}'") from exc


def _parse_time(value: Any, day: Any, base_date: date, tz: tzinfo) -> datetime:
    if not isinstance(day, int) or isinstance(day, bool) or day < 0:
        raise ValueError(f"invalid day offset {day!r}")
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, int) and not isinstance(value, bool):
        # Unquoted HH:MM:SS in YAML 1.1 is read as base-60 seconds since midnight.
        if not 0 <= value < 86400:
            raise ValueError(f"invalid time {value!r}")
        dt = datetime.combine(base_date + timedelta(days=day), time()) + timedelta(seconds=value)
    elif isinstance(value, str):
        text = value.strip()
        try:
            clock = time.fromisoformat(text)
            dt = datetime.combine(base_date + timedelta(days=day), clock)
        except ValueError:
            try:
                dt = datetime.fromisoformat(text)
            except ValueError as exc:
                raise ValueError(f"invalid time {value!r}") from exc
    else:
        raise ValueError(f"invalid time {value!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)  # EC-IN-05: naive times are in the scenario/property timezone
    return dt


def _summarise(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "record"
        parts.append(f"{loc}: {err['msg']}")
    return "; ".join(parts)
