"""Golden tests for Phase 2: memory, rules and alerts on the bundled scenarios (no LLM)."""

import asyncio
from collections import defaultdict
from datetime import datetime, timedelta

import pytest

from app.ingest.clock import ReplayController
from app.ingest.scenario_loader import load_scenario, parse_scenario
from app.memory.state import load_entities
from app.models import Alert, AlertStatus, Severity
from app.perception.sync import Synchroniser
from app.pipeline import Pipeline, RunResult, run_scenario
from app.reasoning.alerts import load_alerts
from app.reasoning.rules import load_rules
from app.storage import db
from tests.conftest import BUNDLED_SCENARIOS, SCENARIOS


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def _run(conn, prop, lexicon, name: str, **kw) -> RunResult:
    scenario = load_scenario(SCENARIOS / f"{name}.yaml", prop.tz)
    return asyncio.run(run_scenario(conn, scenario, prop, lexicon, **kw))


def _by_rule(result: RunResult, rule_id: str) -> list[Alert]:
    return [a for a in result.alerts if a.rule_id == rule_id]


def _local(prop, a: Alert) -> str:
    return a.first_t.astimezone(prop.tz).strftime("%H:%M:%S")


# -- night intrusion ------------------------------------------------------------


def test_alert_raised_at_midnight_for_night_loitering(conn, prop, lexicon) -> None:
    result = _run(conn, prop, lexicon, "night_intrusion")
    [alert] = _by_rule(result, "R-LOITER-NIGHT")  # one loiterer, many frames -> one alert
    assert alert.message == "Person loitering at main gate, 00:01."
    assert _local(prop, alert) == "00:01:00"
    assert alert.severity == Severity.HIGH and alert.hard
    assert len(alert.evidence_frame_ids) >= 3
    assert alert.status == AlertStatus.RESOLVED and alert.note == "moved to driveway"
    assert "ALERT HIGH: Person loitering at main gate, 00:01." in result.log


def test_night_intrusion_alerts_and_memory(conn, prop, lexicon) -> None:
    result = _run(conn, prop, lexicon, "night_intrusion")
    assert sorted(a.rule_id for a in result.alerts) == ["R-LOITER-NIGHT", "R-PERIMETER"]
    [perimeter] = _by_rule(result, "R-PERIMETER")
    assert perimeter.updates == 1  # 23:50 and 23:52 sightings -> one alert
    people = {e.entity_id for e in load_entities(conn, result.run_id) if e.category == "person"}
    assert people == {"P1"}  # the same person across perimeter, driveway and gate


# -- repeat vehicle -------------------------------------------------------------


def test_vehicle_entered_twice_today(conn, prop, lexicon) -> None:
    result = _run(conn, prop, lexicon, "repeat_vehicle")
    messages = [a.message for a in result.alerts]
    assert "Blue Ford F150 entered twice today." in messages
    assert "Unknown vehicle (White van) at main gate, 22:40." in messages
    assert not any("F150" in m and "Unknown" in m for m in messages)  # allow-listed resident
    entities = {e.label: e for e in load_entities(conn, result.run_id)}
    assert entities["Blue Ford F150"].visits_today == 2 and entities["Blue Ford F150"].allow_listed
    van = entities["White van"]
    assert van.plate == "42" and van.plate_partial and van.visits_today == 1


def test_log_does_not_repeat_unchanged_sightings(conn, prop, lexicon) -> None:
    result = _run(conn, prop, lexicon, "normal_day")
    lines = [line for line in result.log if not line.startswith(("ALERT", "RESOLVED"))]
    assert len(lines) == len(set(lines))
    assert "Blue Ford F150 spotted at garage, 12:00." in lines


# -- drone safety -----------------------------------------------------------------


def test_drone_safety_alerts_latch_and_resolve(conn, prop, lexicon) -> None:
    result = _run(conn, prop, lexicon, "drone_low_battery")
    [battery] = _by_rule(result, "R-DRONE-BATTERY")
    assert _local(prop, battery) == "02:13:00" and battery.status != AlertStatus.RESOLVED
    assert battery.message == "Drone battery 19%, return to dock."  # 19 -> 21 -> 19 is one alert
    [gps] = _by_rule(result, "R-DRONE-GPS")
    assert _local(prop, gps) == "02:16:00" and gps.status == AlertStatus.RESOLVED
    [gap] = _by_rule(result, "R-TELEMETRY-GAP")
    assert _local(prop, gap) == "02:17:00" and gap.note == "telemetry resumed"
    [alt] = _by_rule(result, "R-DRONE-ALTITUDE")
    # Opened at 02:18:30 (4 m); the invalid -5 m reading at 02:19 neither re-fires nor resolves it.
    assert alt.resolved_t is not None
    assert alt.resolved_t.astimezone(prop.tz).strftime("%H:%M") == "02:20"
    [geofence] = _by_rule(result, "R-DRONE-GEOFENCE")
    assert geofence.status == AlertStatus.OPEN
    assert all(a.zone != "outside_property" for a in _by_rule(result, "R-UNKNOWN-VEHICLE-NIGHT"))


# -- mixed emergency ---------------------------------------------------------------


def test_mixed_emergency_security_and_safety_together(conn, prop, lexicon) -> None:
    result = _run(conn, prop, lexicon, "mixed_emergency")
    rules = {a.rule_id for a in result.alerts}
    assert rules >= {
        "R-RESTRICTED-ZONE-NIGHT",
        "R-SMOKE",
        "R-FIRE",
        "R-DRONE-BATTERY",
        "R-LADDER-NIGHT",
        "R-GROUP",
    }
    [fire] = _by_rule(result, "R-FIRE")
    assert fire.severity == Severity.CRITICAL and fire.message == "Fire at garage, 01:01."
    families = {
        "security" if a.rule_id in {"R-RESTRICTED-ZONE-NIGHT", "R-GROUP"} else "safety"
        for a in result.alerts
        if a.status != AlertStatus.RESOLVED
    }
    assert families == {"security", "safety"}  # EC-SAFE-01/07: neither hides the other


def test_normal_day_raises_nothing_serious(conn, prop, lexicon) -> None:
    result = _run(conn, prop, lexicon, "normal_day")
    assert all(a.severity.rank <= Severity.LOW.rank for a in result.alerts)


def test_ec_in_13_frames_only_gives_one_gap_alert(conn, prop, lexicon) -> None:
    events = [{"t": f"02:{m:02d}:00", "frame": "garden quiet"} for m in range(6)]
    scenario = parse_scenario({"id": "f", "base_date": "2026-12-16", "events": events}, prop.tz)
    result = asyncio.run(run_scenario(conn, scenario, prop, lexicon))
    assert [a.rule_id for a in result.alerts] == ["R-TELEMETRY-GAP"]


# -- invariants over every bundled scenario -----------------------------------------


@pytest.mark.parametrize("name", BUNDLED_SCENARIOS)
def test_i1_one_alert_per_incident(conn, prop, lexicon, name: str) -> None:
    """No two alerts for the same key overlap within the rule's cooldown."""
    result = _run(conn, prop, lexicon, name)
    rules = {r.id: r for r in load_rules(prop, lexicon)}
    groups: dict[tuple, list[Alert]] = defaultdict(list)
    for a in result.alerts:
        rule = rules[a.rule_id]
        key = (
            (a.rule_id,)
            if rule.latched
            else (a.rule_id, a.entity_id, None if rule.dedupe == "entity" else a.zone)
        )
        groups[key].append(a)
    for alerts in groups.values():
        for earlier, later in zip(alerts, alerts[1:], strict=False):
            rule = rules[earlier.rule_id]
            ended = earlier.resolved_t or earlier.last_t + timedelta(seconds=rule.cooldown_s)
            assert later.first_t >= ended, (earlier, later)


class _FakeSleep:
    async def __call__(self, seconds: float) -> None:
        await asyncio.sleep(0)


@pytest.mark.parametrize("name", BUNDLED_SCENARIOS)
def test_i3_speed_does_not_change_alerts(conn, prop, lexicon, name: str) -> None:
    instant = _run(conn, prop, lexicon, name)
    fast = _run(conn, prop, lexicon, name, controller=ReplayController(600, sleep=_FakeSleep()))
    summary = lambda r: [(a.rule_id, a.message, a.status, a.updates) for a in r.alerts]  # noqa: E731
    assert summary(instant) == summary(fast)


# -- restart ----------------------------------------------------------------------


def test_ec_ent_11_restart_mid_run_continues_the_same_memory(conn, prop, lexicon) -> None:
    rules = load_rules(prop, lexicon)
    scenario = load_scenario(SCENARIOS / "night_intrusion.yaml", prop.tz)
    cut = datetime(2026, 12, 16, 0, 0, 30, tzinfo=prop.tz)
    first = [e for e in scenario.events if e.t <= cut]
    rest = [e for e in scenario.events if e.t > cut]

    run_id = db.create_run(conn, scenario.id, scenario.title, "live", None)
    result = RunResult(run_id=run_id, status="running")
    before = Pipeline(conn, run_id, prop, lexicon, rules)
    sync = Synchroniser(2, 2)
    for event in first:
        for item in sync.push(event):
            before.handle(result, item)
    for item in sync.flush():
        before.handle(result, item)
    conn.commit()

    after = Pipeline(conn, run_id, prop, lexicon, rules, resume=True)  # "process restarted"
    sync = Synchroniser(2, 2)
    for event in rest:
        for item in sync.push(event):
            after.handle(result, item)
    for item in sync.flush():
        after.handle(result, item)
    conn.commit()

    [alert] = [a for a in load_alerts(conn, run_id) if a.rule_id == "R-LOITER-NIGHT"]
    assert alert.message == "Person loitering at main gate, 00:01."  # dwell survived the restart
    assert {e.entity_id for e in load_entities(conn, run_id) if e.category == "person"} == {"P1"}
