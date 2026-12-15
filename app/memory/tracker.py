"""Attribute-based entity tracker and visit counting (architecture §4.3, task 2.1; assumption A6).

Matching rules (edge cases EC-ENT-*):
- Types must agree; a generic `vehicle.unknown` can match any specific vehicle type.
- Any conflicting known attribute (colour, make, model, clothing, full plate) -> no match
  (EC-ENT-04). A matching full plate wins over everything else (EC-ENT-05).
- A detection sharing at least one distinguishing attribute matches regardless of time; one
  sharing none (e.g. "pickup" after "blue Ford F150") matches only if the entity was seen within
  `visit_gap` (EC-ENT-03, EC-ENT-09).
- One entity per detection per frame: two F150s in the same frame are two entities (EC-ENT-01).
- Groups ("two men") only match groups (EC-ENT-08).

Visits: a new visit starts when the entity reappears after being absent longer than `visit_gap`
(strictly, EC-ENT-06) or after it was seen leaving. `visits_today` resets at the property's day
boundary; an ongoing visit counts once for the new day (EC-ENT-07).
"""

from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.models import Detection
from app.property import PropertyConfig
from app.timeutil import from_db, to_db

_ID_PREFIX = {"person": "P", "vehicle": "V", "animal": "A", "hazard": "H", "object": "O"}
_LEAVING = {"leaving", "fleeing"}
RECENT_FRAMES = 10


def _types_compatible(a: str, b: str) -> bool:
    if a == b:
        return True
    if a.startswith("vehicle.") and b.startswith("vehicle."):
        return "vehicle.unknown" in (a, b)
    return False


@dataclass
class Entity:
    entity_id: str
    type: str
    label: str
    first_seen: datetime
    last_seen: datetime
    last_zone: str
    today: str
    colour: str | None = None
    make: str | None = None
    model: str | None = None
    plate: str | None = None
    plate_partial: bool = False
    clothing: list[str] = field(default_factory=list)
    gender: str | None = None
    group_size: int = 1
    allow_listed: bool = False
    allow_label: str | None = None
    visit_count: int = 1
    visits_today: int = 1
    last_action: str | None = None
    confidence: float = 0.0
    recent_frames: dict[str, list[int]] = field(default_factory=dict)  # zone -> frame ids

    @property
    def category(self) -> str:
        return self.type.split(".")[0]

    @property
    def signature(self) -> str:
        parts = [self.type, self.colour, self.make, self.model, self.plate, *sorted(self.clothing)]
        return "|".join(p or "-" for p in parts)

    def frames_in(self, zone: str) -> list[int]:
        return list(self.recent_frames.get(zone, []))

    def to_state(self) -> dict[str, Any]:
        data = asdict(self)
        data["first_seen"] = to_db(self.first_seen)
        data["last_seen"] = to_db(self.last_seen)
        return data

    @classmethod
    def from_state(cls, data: dict[str, Any]) -> "Entity":
        data = dict(data)
        data["first_seen"] = from_db(data["first_seen"])
        data["last_seen"] = from_db(data["last_seen"])
        return cls(**data)


@dataclass(frozen=True)
class Observation:
    entity: Entity
    detection: Detection
    frame_id: int
    zone: str
    t: datetime
    new_entity: bool
    new_visit: bool
    zone_changed: bool
    action_changed: bool

    @property
    def noteworthy(self) -> bool:
        """Worth a log line: something changed (stops a parked car being logged every frame)."""
        return self.new_entity or self.new_visit or self.zone_changed or self.action_changed


class EntityTracker:
    def __init__(self, prop: PropertyConfig, entities: list[Entity] | None = None) -> None:
        self.prop = prop
        self._visit_gap = timedelta(seconds=prop.thresholds.visit_gap_s)
        self._anonymous_window = timedelta(seconds=prop.thresholds.anonymous_match_s)
        self.entities: dict[str, Entity] = {e.entity_id: e for e in entities or []}
        self._counters: dict[str, int] = {}
        for e in self.entities.values():
            prefix = _ID_PREFIX.get(e.category, "U")
            number = int(e.entity_id[len(prefix) :] or 0)
            self._counters[prefix] = max(self._counters.get(prefix, 0), number)

    def day_key(self, t: datetime) -> str:
        boundary = self.prop.day_boundary
        local = t.astimezone(self.prop.tz) - timedelta(hours=boundary.hour, minutes=boundary.minute)
        return local.date().isoformat()

    def observe(
        self,
        detections: tuple[Detection, ...] | list[Detection],
        frame_id: int,
        zone: str,
        t: datetime,
    ) -> list[Observation]:
        used: set[str] = set()
        out: list[Observation] = []
        for det in detections:
            entity = self._match(det, t, used)
            if entity is None:
                entity = self._create(det, frame_id, zone, t)
                obs = Observation(entity, det, frame_id, zone, t, True, True, True, True)
            else:
                obs = self._update(entity, det, frame_id, zone, t)
            used.add(entity.entity_id)
            out.append(obs)
        return out

    # -- matching ------------------------------------------------------------

    def _compare(self, e: Entity, d: Detection) -> int | None:
        """Number of shared distinguishing attributes, or None if they conflict."""
        if not _types_compatible(e.type, d.type):
            return None
        if (e.group_size > 1) != (d.count > 1):
            return None
        shared = 0
        if e.plate and d.plate:
            if not e.plate_partial and not d.plate_partial:
                return 100 if e.plate == d.plate else None  # full plates decide outright
            full, part = (e.plate, d.plate) if d.plate_partial else (d.plate, e.plate)
            if not full.endswith(part):
                return None
            shared += 1
        for attr in ("colour", "make", "model"):
            a, b = getattr(e, attr), getattr(d, attr)
            if a and b:
                if a.lower() != b.lower():
                    return None
                shared += 1
        if e.clothing and d.clothing:
            if not set(e.clothing) & set(d.clothing):
                return None
            shared += 1
        # "a man" and "a woman" are different people, but gender alone isn't enough to re-identify.
        if e.gender and d.gender and e.gender != d.gender:
            return None
        return shared

    def _match(self, d: Detection, t: datetime, used: set[str]) -> Entity | None:
        best: tuple[int, datetime] | None = None
        best_entity: Entity | None = None
        for e in self.entities.values():
            if e.entity_id in used:
                continue
            shared = self._compare(e, d)
            if shared is None:
                continue
            # Nothing shared (e.g. a bare "person"): only a very recent sighting is the same one.
            if shared == 0 and t - e.last_seen > self._anonymous_window:
                continue
            key = (shared, e.last_seen)
            if best is None or key > best:
                best, best_entity = key, e
        return best_entity

    # -- create / update -----------------------------------------------------

    def _create(self, d: Detection, frame_id: int, zone: str, t: datetime) -> Entity:
        prefix = _ID_PREFIX.get(d.category, "U")
        self._counters[prefix] = self._counters.get(prefix, 0) + 1
        entity = Entity(
            entity_id=f"{prefix}{self._counters[prefix]}",
            type=d.type,
            label=d.label(),
            first_seen=t,
            last_seen=t,
            last_zone=zone,
            today=self.day_key(t),
            colour=d.colour,
            make=d.make,
            model=d.model,
            plate=d.plate,
            plate_partial=d.plate_partial,
            clothing=list(d.clothing),
            gender=d.gender,
            group_size=d.count,
            last_action=d.action,
            confidence=d.confidence,
            recent_frames={zone: [frame_id]},
        )
        self._check_allow_list(entity)
        self.entities[entity.entity_id] = entity
        return entity

    def _update(
        self, e: Entity, d: Detection, frame_id: int, zone: str, t: datetime
    ) -> Observation:
        # A late (out-of-order) sighting adds evidence but never moves the entity back in time.
        late = t < e.last_seen
        gap = t - e.last_seen
        left = e.last_action in _LEAVING and d.action not in _LEAVING
        new_visit = not late and (gap > self._visit_gap or left)
        day = self.day_key(t)
        if new_visit:
            e.visit_count += 1
        if not late and day != e.today:
            e.today = day
            e.visits_today = 1
        elif new_visit:
            e.visits_today += 1

        zone_changed = not late and zone != e.last_zone
        action_changed = not late and d.action is not None and d.action != e.last_action
        # Fill in attributes we didn't know; never overwrite known ones.
        if e.type == "vehicle.unknown" and d.type != "vehicle.unknown":
            e.type = d.type
        for attr in ("colour", "make", "model"):
            if getattr(e, attr) is None and getattr(d, attr):
                setattr(e, attr, getattr(d, attr))
        if d.plate and (e.plate is None or (e.plate_partial and not d.plate_partial)):
            e.plate, e.plate_partial = d.plate, d.plate_partial
        for item in d.clothing:
            if item not in e.clothing:
                e.clothing.append(item)
        e.gender = e.gender or d.gender
        e.group_size = max(e.group_size, d.count)
        e.label = self._label(e)
        if not late:
            e.last_seen = t
            e.last_zone = zone
            if d.action is not None:
                e.last_action = d.action
        e.confidence = max(e.confidence, d.confidence)
        frames = deque(e.recent_frames.get(zone, []), maxlen=RECENT_FRAMES)
        frames.append(frame_id)
        e.recent_frames[zone] = list(frames)
        self._check_allow_list(e)
        return Observation(e, d, frame_id, zone, t, False, new_visit, zone_changed, action_changed)

    def _label(self, e: Entity) -> str:
        return Detection(
            type=e.type,
            colour=e.colour,
            make=e.make,
            model=e.model,
            clothing=tuple(e.clothing),
            count=e.group_size,
        ).label()

    def _check_allow_list(self, e: Entity) -> None:
        """Allow-list entries need identifying attributes; role-only entries are ignored."""
        if e.allow_listed:
            return
        for entry in self.prop.allow_list:
            if not (_types_compatible(entry.type, e.type) or entry.type == e.category):
                continue
            if entry.plate and e.plate and not e.plate_partial:
                if entry.plate == e.plate:
                    e.allow_listed, e.allow_label = True, entry.label
                    return
                continue
            wanted = {
                a: getattr(entry, a) for a in ("colour", "make", "model") if getattr(entry, a)
            }
            if not wanted:
                continue
            if all((getattr(e, a) or "").lower() == v.lower() for a, v in wanted.items()):
                e.allow_listed, e.allow_label = True, entry.label
                return
