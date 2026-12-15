import copy
from datetime import datetime, time, timedelta

import pytest

from app.memory.tracker import EntityTracker, Observation
from app.models import Detection, FrameEvent, Severity, TelemetryEvent
from app.property import PropertyConfig
from app.reasoning.rules import RuleEngine, RuleError, TimeWindow, load_rules, parse_rules

BASE = {
    "id": "R-TEST",
    "description": "Test rule",
    "family": "security",
    "when": {"object": "person"},
    "severity": "low",
    "hard": False,
    "template": "Test at {zone}, {time}.",
}


def rule(**overrides) -> dict:
    data = copy.deepcopy(BASE)
    data.update(overrides)
    return data


@pytest.fixture(scope="module")
def rules(prop, lexicon):
    return load_rules(prop, lexicon)


@pytest.fixture
def engine(rules, prop) -> RuleEngine:
    return RuleEngine(rules, prop)


def _obs(prop: PropertyConfig, t: datetime, zone: str, d: Detection) -> Observation:
    return EntityTracker(prop).observe([d], 1, zone, t)[0]


def _local(prop, h: int, m: int, day: int = 15) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=prop.tz)


def test_bundled_rules_load_with_every_kind(rules) -> None:
    kinds = {r.kind for r in rules}
    assert kinds == {"entity", "frame", "telemetry", "gap"}
    assert all(r.hard for r in rules if r.family == "safety")


@pytest.mark.parametrize(
    ("clock", "inside"),
    [
        (time(23, 59), True),
        (time(0, 0), True),
        (time(4, 59), True),
        (time(5, 0), False),
        (time(21, 59), False),
        (time(22, 0), True),
        (time(12, 0), False),
    ],
)
def test_ec_rule_01_window_wraps_midnight(clock: time, inside: bool) -> None:
    assert TimeWindow(start=time(22), end=time(5)).contains(clock) is inside


@pytest.mark.parametrize(
    "bad",
    [
        rule(
            when={"object": "person", "time_window": {"start": "22:00", "end": "22:00"}}
        ),  # EC-RULE-02
        rule(when={"object": "person", "colour_of_sky": "blue"}),  # EC-RULE-03 unknown key
        rule(when={"object": "person", "battery_pct_lt": 20}),  # mixed kinds
        rule(when={"zone_in": ["gate"]}),  # no kind at all
        rule(resolve_when={"battery_pct_gte": 25}),  # resolve_when on an entity rule
        rule(when={"object": "person", "zone_in": ["moon"]}),  # EC-RULE-09
        rule(when={"object": "spaceship"}),
        rule(severity="apocalyptic"),
        rule(id="bad id"),
    ],
)
def test_invalid_rules_fail_fast(prop, lexicon, bad: dict) -> None:
    with pytest.raises(RuleError):
        parse_rules([bad], prop, lexicon)


def test_ec_rule_04_duplicate_ids(prop, lexicon) -> None:
    with pytest.raises(RuleError, match="duplicate"):
        parse_rules([rule(), rule()], prop, lexicon)


def test_ec_rule_05_bad_template_falls_back(prop, lexicon) -> None:
    [r] = parse_rules([rule(template="{nonexistent} at {zone}")], prop, lexicon)
    message = RuleEngine([r], prop).render(r, _local(prop, 10, 0), "gate", {})
    assert message == "Test rule at main gate, 10:00."


def test_ec_rule_06_hits_ordered_by_severity_then_id(engine, prop) -> None:
    obs = _obs(prop, _local(prop, 23, 30), "back_door", Detection(type="person"))
    hits = engine.evaluate_observation(obs, dwell_s=90)
    assert [h.rule_id for h in hits] == ["R-LOITER-NIGHT", "R-RESTRICTED-ZONE-NIGHT"]
    assert all(h.severity == Severity.HIGH for h in hits)


@pytest.mark.parametrize(
    ("hh", "mm", "day", "fires"),
    [(21, 59, 15, False), (22, 0, 15, True), (4, 59, 16, True), (5, 0, 16, False)],
)
def test_ec_dwell_06_07_loitering_needs_dwell_and_night(engine, prop, hh, mm, day, fires) -> None:
    obs = _obs(prop, _local(prop, hh, mm, day), "gate", Detection(type="person"))
    assert any(h.rule_id == "R-LOITER-NIGHT" for h in engine.evaluate_observation(obs, 61)) is fires
    assert not any(h.rule_id == "R-LOITER-NIGHT" for h in engine.evaluate_observation(obs, 59))


def test_ec_rule_10_low_confidence_does_not_fire(engine, prop) -> None:
    obs = _obs(prop, _local(prop, 23, 0), "back_door", Detection(type="person", confidence=0.5))
    assert engine.evaluate_observation(obs, 120) == []


def test_ec_rule_11_empty_rule_set(prop) -> None:
    obs = _obs(prop, _local(prop, 23, 0), "back_door", Detection(type="person"))
    assert RuleEngine([], prop).evaluate_observation(obs, 120) == []


def test_frame_text_rule(engine, prop) -> None:
    frame = FrameEvent(
        drone_id="d", t=_local(prop, 23, 0), frame_id=1, description="Gate left open"
    )
    assert [h.rule_id for h in engine.evaluate_frame(frame, "gate")] == ["R-GATE-OPEN-NIGHT"]
    day = frame.model_copy(update={"t": _local(prop, 12, 0)})
    assert engine.evaluate_frame(day, "gate") == []


def _tel(prop, **kw) -> TelemetryEvent:
    return TelemetryEvent(drone_id="d", t=_local(prop, 2, 0, 16), **kw)


def test_ec_rule_08_battery_hysteresis(engine, prop) -> None:
    hits, recovered = engine.evaluate_telemetry(_tel(prop, battery_pct=19), "garage")
    assert [h.rule_id for h in hits] == ["R-DRONE-BATTERY"]
    assert hits[0].template_message == "Drone battery 19%, return to dock."
    _, recovered = engine.evaluate_telemetry(_tel(prop, battery_pct=21), "garage")
    assert "R-DRONE-BATTERY" not in recovered
    _, recovered = engine.evaluate_telemetry(_tel(prop, battery_pct=26), "garage")
    assert "R-DRONE-BATTERY" in recovered


def test_invalid_telemetry_neither_fires_nor_resolves(engine, prop) -> None:
    tel = _tel(prop, battery_pct=150, alt_m=-5)
    hits, recovered = engine.evaluate_telemetry(tel, "garage")
    assert hits == []
    assert "R-DRONE-BATTERY" not in recovered and "R-DRONE-ALTITUDE" not in recovered


def test_gap_rule(engine, prop) -> None:
    t = _local(prop, 2, 17, 16)
    assert engine.evaluate_gap(t, 29, "garage", 1) == []
    [hit] = engine.evaluate_gap(t, 60, "garage", 1)
    assert hit.template_message == "No drone telemetry for 60 s, 02:17."
    assert t - timedelta(seconds=60) < t
