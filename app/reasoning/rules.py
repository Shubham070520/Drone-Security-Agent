"""Rule DSL loader and evaluator (architecture §4.4, task 2.4).

Rules are data (`rules.yaml`). Each rule has one *kind*, decided by its conditions:
- **entity**: an object is present (`object`, plus zone/time/dwell/visits/count/allow-list filters)
- **frame**: the frame text mentions something (`text_any`), e.g. "gate left open"
- **telemetry**: drone readings (`battery_pct_lt`, `gps_fix_in`, `alt_m_outside`, ...)
- **gap**: no telemetry for a while (`telemetry_gap_s_gte`)

Telemetry and gap alerts are *latched*: they stay open until `resolve_when` holds (hysteresis,
EC-RULE-08). Bad rule files fail fast at start-up (EC-RULE-02/03/04/09).
"""

import string
from datetime import datetime, time
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.memory.tracker import Observation
from app.models import FrameEvent, RuleHit, Severity, TelemetryEvent
from app.perception.parser_rules import Lexicon
from app.property import OUTSIDE_ZONE, RESERVED_ZONE_IDS, PropertyConfig

RULES_PATH = Path(__file__).with_name("rules.yaml")
DEFAULT_MIN_CONFIDENCE = 0.6
_VISITS_WORDS = {1: "once", 2: "twice", 3: "three times"}

RuleKind = Literal["entity", "frame", "telemetry", "gap"]
_TELEMETRY_KEYS = (
    "battery_pct_lt",
    "battery_pct_gte",
    "gps_fix_in",
    "alt_m_outside",
    "alt_m_inside",
    "outside_property",
)


class RuleError(ValueError):
    """The rule file is unusable."""


class TimeWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: time
    end: time

    @model_validator(mode="after")
    def _not_empty(self) -> "TimeWindow":
        if self.start == self.end:
            raise ValueError("time window start and end must differ")
        return self

    def contains(self, value: time) -> bool:
        """Start inclusive, end exclusive; wraps past midnight when start > end (EC-RULE-01)."""
        if self.start < self.end:
            return self.start <= value < self.end
        return value >= self.start or value < self.end


class When(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # entity
    object: str | None = None
    allow_listed: bool | None = None
    dwell_seconds_gte: float | None = None
    visits_today_gte: int | None = None
    on_new_visit: bool = False
    count_gte: int | None = None
    min_confidence: float = DEFAULT_MIN_CONFIDENCE
    # frame
    text_any: list[str] | None = None
    # entity + frame
    zone_in: list[str] | None = None
    zone_not_in: list[str] | None = None
    time_window: TimeWindow | Literal["night"] | None = None
    # telemetry
    battery_pct_lt: float | None = None
    battery_pct_gte: float | None = None
    gps_fix_in: list[Literal["none", "2D", "3D"]] | None = None
    alt_m_outside: tuple[float, float] | None = None
    alt_m_inside: tuple[float, float] | None = None
    outside_property: bool | None = None
    # gap
    telemetry_gap_s_gte: float | None = None

    @property
    def kind(self) -> RuleKind:
        if self.telemetry_gap_s_gte is not None:
            return "gap"
        if any(getattr(self, k) is not None for k in _TELEMETRY_KEYS):
            return "telemetry"
        if self.object is not None:
            return "entity"
        if self.text_any:
            return "frame"
        raise ValueError("a rule needs an object, text_any, telemetry or gap condition")

    @model_validator(mode="after")
    def _one_kind(self) -> "When":
        kind = self.kind
        entity_only = [
            self.allow_listed,
            self.dwell_seconds_gte,
            self.visits_today_gte,
            self.count_gte,
        ]
        if kind in ("telemetry", "gap") and (
            self.object
            or self.text_any
            or self.zone_in
            or self.time_window
            or any(v is not None for v in entity_only)
        ):
            raise ValueError("telemetry/gap conditions cannot be mixed with object/zone/time ones")
        if kind == "frame" and any(v is not None for v in entity_only):
            raise ValueError("text_any rules cannot use entity conditions")
        return self


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^R-[A-Z0-9-]+$")
    description: str
    family: Literal["security", "safety"]
    when: When
    resolve_when: When | None = None
    severity: Severity
    hard: bool
    cooldown_s: float = Field(default=300, ge=0)
    # entity_zone: one alert per (entity, zone); entity: one per entity wherever it goes.
    dedupe: Literal["entity_zone", "entity"] = "entity_zone"
    # Resolve when the entity leaves the zone. False for hazards: they expire after the cooldown.
    resolve_on_leave: bool = True
    template: str

    @field_validator("severity", mode="before")
    @classmethod
    def _upper(cls, value: Any) -> Any:
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _resolve_only_for_latched(self) -> "Rule":
        if self.resolve_when is not None and self.kind not in ("telemetry", "gap"):
            raise ValueError("resolve_when is only for telemetry/gap rules")
        return self

    @property
    def kind(self) -> RuleKind:
        return self.when.kind

    @property
    def latched(self) -> bool:
        return self.kind in ("telemetry", "gap")

    @property
    def uses_dwell(self) -> bool:
        return self.when.dwell_seconds_gte is not None


def load_rules(prop: PropertyConfig, lexicon: Lexicon, path: Path = RULES_PATH) -> list[Rule]:
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or []
    except (OSError, yaml.YAMLError) as exc:
        raise RuleError(f"{path}: cannot read rules: {exc}") from exc
    return parse_rules(data, prop, lexicon, source=str(path))


def parse_rules(
    data: Any, prop: PropertyConfig, lexicon: Lexicon, source: str = "<rules>"
) -> list[Rule]:
    if not isinstance(data, list):
        raise RuleError(f"{source}: rules file must be a list")
    rules: list[Rule] = []
    zone_ids = {z.id for z in prop.zones} | RESERVED_ZONE_IDS
    for i, raw in enumerate(data):
        try:
            rule = Rule.model_validate(raw)
        except ValidationError as exc:
            rid = raw.get("id", f"#{i}") if isinstance(raw, dict) else f"#{i}"
            raise RuleError(f"{source}: rule {rid} is invalid:\n{exc}") from exc
        for z in (rule.when.zone_in or []) + (rule.when.zone_not_in or []):
            if z not in zone_ids:
                raise RuleError(f"{source}: rule {rule.id} refers to unknown zone '{z}'")
        obj = rule.when.object
        if obj and obj not in lexicon.types and obj not in lexicon.categories:
            raise RuleError(f"{source}: rule {rule.id} refers to unknown object '{obj}'")
        rules.append(rule)
    ids = [r.id for r in rules]
    dupes = sorted({r for r in ids if ids.count(r) > 1})
    if dupes:
        raise RuleError(f"{source}: duplicate rule ids {dupes}")
    return rules


class RuleEngine:
    def __init__(self, rules: list[Rule], prop: PropertyConfig) -> None:
        self.prop = prop
        self.rules = {r.id: r for r in rules}
        self._by_kind: dict[str, list[Rule]] = {}
        for r in rules:
            self._by_kind.setdefault(r.kind, []).append(r)

    def of_kind(self, kind: RuleKind) -> list[Rule]:
        return self._by_kind.get(kind, [])

    # -- condition helpers ---------------------------------------------------

    def _in_window(self, w: When, t: datetime) -> bool:
        if w.time_window is None:
            return True
        window = (
            TimeWindow(
                start=self.prop.thresholds.night_window.start,
                end=self.prop.thresholds.night_window.end,
            )
            if w.time_window == "night"
            else w.time_window
        )
        return window.contains(t.astimezone(self.prop.tz).time().replace(microsecond=0))

    @staticmethod
    def _zone_ok(w: When, zone: str) -> bool:
        if w.zone_in is not None and zone not in w.zone_in:
            return False
        return not (w.zone_not_in is not None and zone in w.zone_not_in)

    @staticmethod
    def _object_ok(w: When, type_: str) -> bool:
        if w.object is None:
            return True
        return type_ == w.object or type_.split(".")[0] == w.object

    def _telemetry_ok(self, w: When, tel: TelemetryEvent, zone: str) -> bool:
        # Missing/invalid readings never satisfy a condition (EC-IN-15).
        checks: list[bool] = []
        if w.battery_pct_lt is not None:
            checks.append(tel.battery_pct is not None and tel.battery_pct < w.battery_pct_lt)
        if w.battery_pct_gte is not None:
            checks.append(tel.battery_pct is not None and tel.battery_pct >= w.battery_pct_gte)
        if w.gps_fix_in is not None:
            checks.append(tel.gps_fix is not None and tel.gps_fix in w.gps_fix_in)
        if w.alt_m_outside is not None:
            lo, hi = w.alt_m_outside
            checks.append(tel.alt_m is not None and not lo <= tel.alt_m <= hi)
        if w.alt_m_inside is not None:
            lo, hi = w.alt_m_inside
            checks.append(tel.alt_m is not None and lo <= tel.alt_m <= hi)
        if w.outside_property is not None:
            known = tel.has_position
            checks.append(known and (zone == OUTSIDE_ZONE) == w.outside_property)
        return bool(checks) and all(checks)

    # -- evaluation ----------------------------------------------------------

    def evaluate_observation(self, obs: Observation, dwell_s: float) -> list[RuleHit]:
        hits = []
        e, d = obs.entity, obs.detection
        for rule in self.of_kind("entity"):
            w = rule.when
            if not self._object_ok(w, e.type):
                continue
            if d.confidence < w.min_confidence:
                continue  # EC-RULE-10 / EC-PARSE-17
            if not (self._zone_ok(w, obs.zone) and self._in_window(w, obs.t)):
                continue
            if w.allow_listed is not None and e.allow_listed != w.allow_listed:
                continue
            if w.dwell_seconds_gte is not None and dwell_s < w.dwell_seconds_gte:
                continue
            if w.visits_today_gte is not None and e.visits_today < w.visits_today_gte:
                continue
            if w.on_new_visit and not obs.new_visit:
                continue
            if w.count_gte is not None and e.group_size < w.count_gte:
                continue
            values = {
                "label": e.label,
                "entity_id": e.entity_id,
                "visits_today": e.visits_today,
                "visits_word": _VISITS_WORDS.get(e.visits_today, f"{e.visits_today} times"),
                "dwell_s": int(dwell_s),
                "count": e.group_size,
            }
            hits.append(
                self._hit(rule, obs.t, obs.zone, e.entity_id, e.frames_in(obs.zone), values)
            )
        return self._ordered(hits)

    def evaluate_frame(self, frame: FrameEvent, zone: str) -> list[RuleHit]:
        hits = []
        text = " ".join(frame.description.lower().split())
        for rule in self.of_kind("frame"):
            w = rule.when
            if not (self._zone_ok(w, zone) and self._in_window(w, frame.t)):
                continue
            if any(phrase.lower() in text for phrase in w.text_any or []):
                hits.append(self._hit(rule, frame.t, zone, None, [frame.frame_id], {}))
        return self._ordered(hits)

    def evaluate_telemetry(self, tel: TelemetryEvent, zone: str) -> tuple[list[RuleHit], list[str]]:
        """Returns (hits, ids of latched rules whose resolve condition now holds)."""
        hits, resolved = [], []
        for rule in self.of_kind("telemetry"):
            if self._telemetry_ok(rule.when, tel, zone):
                values = {
                    "battery_pct": None if tel.battery_pct is None else round(tel.battery_pct),
                    "gps_fix": tel.gps_fix,
                    "alt_m": None if tel.alt_m is None else round(tel.alt_m),
                }
                hits.append(self._hit(rule, tel.t, zone, None, [], values, tel.drone_id))
            elif rule.resolve_when is not None:
                if self._telemetry_ok(rule.resolve_when, tel, zone):
                    resolved.append(rule.id)
            else:
                resolved.append(rule.id)  # no hysteresis: condition no longer holds
        return self._ordered(hits), resolved

    def evaluate_gap(
        self, t: datetime, gap_s: float, zone: str, frame_id: int, drone_id: str | None = None
    ) -> list[RuleHit]:
        hits = []
        for rule in self.of_kind("gap"):
            if gap_s >= (rule.when.telemetry_gap_s_gte or 0):
                values = {"gap_s": int(gap_s)}
                hits.append(self._hit(rule, t, zone, None, [frame_id], values, drone_id))
        return hits

    # -- rendering -----------------------------------------------------------

    def _hit(
        self,
        rule: Rule,
        t: datetime,
        zone: str,
        entity_id: str | None,
        frames: list[int],
        values: dict,
        drone_id: str | None = None,
    ) -> RuleHit:
        return RuleHit(
            rule_id=rule.id,
            severity=rule.severity,
            hard=rule.hard,
            entity_id=entity_id,
            zone=zone,
            drone_id=drone_id,
            t=t,
            evidence_frame_ids=tuple(frames),
            template_message=self.render(rule, t, zone, values),
        )

    def render(self, rule: Rule, t: datetime, zone: str, values: dict) -> str:
        context = {
            "zone": self.prop.zone_name(zone),
            "zone_id": zone,
            "time": t.astimezone(self.prop.tz).strftime("%H:%M"),
            **values,
        }
        try:
            if any(
                context.get(f) is None
                for _, f, _, _ in string.Formatter().parse(rule.template)
                if f
            ):
                raise KeyError("missing value")
            return rule.template.format(**context)
        except (KeyError, IndexError, ValueError):
            # EC-RULE-05: a template with an unknown or empty field still yields a usable message.
            return f"{rule.description} at {context['zone']}, {context['time']}."

    @staticmethod
    def _ordered(hits: list[RuleHit]) -> list[RuleHit]:
        """Most severe first, then rule id (EC-RULE-06)."""
        return sorted(hits, key=lambda h: (-h.severity.rank, h.rule_id))
