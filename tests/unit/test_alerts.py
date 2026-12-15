from datetime import datetime, timedelta

import pytest

from app.models import AlertStatus, RuleHit, Severity
from app.reasoning.alerts import AlertManager, AlertTransitionError, load_alerts
from app.reasoning.rules import load_rules
from app.storage import db


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def manager(conn, prop, lexicon) -> AlertManager:
    run_id = db.create_run(conn, "s", "S", "live", None)
    return AlertManager(conn, run_id, {r.id: r for r in load_rules(prop, lexicon)})


def hit(
    manager: AlertManager, rule_id: str, t: datetime, entity="P1", zone="gate", frames=(1,)
) -> RuleHit:
    rule = manager.rules[rule_id]
    return RuleHit(
        rule_id=rule_id,
        severity=rule.severity,
        hard=rule.hard,
        entity_id=entity,
        zone=zone,
        t=t,
        evidence_frame_ids=frames,
        template_message=f"{rule_id} message",
    )


def test_ec_alert_01_repeat_within_cooldown_updates(manager, t0) -> None:
    first = manager.handle_hit(hit(manager, "R-LOITER-NIGHT", t0, frames=(1,)))
    second = manager.handle_hit(
        hit(manager, "R-LOITER-NIGHT", t0 + timedelta(seconds=60), frames=(2,))
    )
    assert (first.kind, second.kind) == ("opened", "updated")
    assert second.alert.alert_id == first.alert.alert_id
    assert second.alert.evidence_frame_ids == [1, 2] and second.alert.status == AlertStatus.UPDATED
    assert len(manager.alerts) == 1


def test_ec_alert_02_after_cooldown_opens_new(manager, t0) -> None:
    manager.handle_hit(hit(manager, "R-LOITER-NIGHT", t0))
    later = manager.handle_hit(hit(manager, "R-LOITER-NIGHT", t0 + timedelta(seconds=301)))
    assert later.kind == "opened" and len(manager.alerts) == 2


def test_different_entity_or_zone_is_a_different_alert(manager, t0) -> None:
    manager.handle_hit(hit(manager, "R-LOITER-NIGHT", t0))
    manager.handle_hit(hit(manager, "R-LOITER-NIGHT", t0, entity="P2"))
    manager.handle_hit(hit(manager, "R-LOITER-NIGHT", t0, zone="garage"))
    assert len(manager.alerts) == 3


def test_entity_dedupe_ignores_zone(manager, t0) -> None:
    manager.handle_hit(hit(manager, "R-UNKNOWN-VEHICLE-NIGHT", t0, entity="V1", zone="gate"))
    change = manager.handle_hit(
        hit(
            manager,
            "R-UNKNOWN-VEHICLE-NIGHT",
            t0 + timedelta(minutes=5),
            entity="V1",
            zone="driveway",
        )
    )
    assert change.kind == "updated" and len(manager.alerts) == 1


def test_ec_alert_03_acknowledged_stays_acknowledged(manager, t0) -> None:
    opened = manager.handle_hit(hit(manager, "R-LOITER-NIGHT", t0))
    manager.acknowledge(opened.alert.alert_id)
    change = manager.handle_hit(hit(manager, "R-LOITER-NIGHT", t0 + timedelta(seconds=30)))
    assert change.alert.status == AlertStatus.ACKNOWLEDGED and change.alert.updates == 1


def test_ec_alert_04_resolved_is_never_reopened(manager, t0) -> None:
    opened = manager.handle_hit(hit(manager, "R-LOITER-NIGHT", t0))
    manager.resolve(opened.alert.alert_id, t0 + timedelta(seconds=10), "left")
    again = manager.handle_hit(hit(manager, "R-LOITER-NIGHT", t0 + timedelta(seconds=20)))
    assert again.kind == "opened" and again.alert.alert_id != opened.alert.alert_id
    assert manager.alerts[opened.alert.alert_id].status == AlertStatus.RESOLVED


def test_ec_alert_09_illegal_transitions(manager, t0) -> None:
    opened = manager.handle_hit(hit(manager, "R-LOITER-NIGHT", t0))
    manager.resolve(opened.alert.alert_id, t0, "done")
    with pytest.raises(AlertTransitionError):
        manager.acknowledge(opened.alert.alert_id)
    with pytest.raises(AlertTransitionError):
        manager.resolve(opened.alert.alert_id, t0, "again")


def test_latched_alerts_stay_one_until_resolved(manager, t0) -> None:
    first = manager.handle_hit(hit(manager, "R-DRONE-BATTERY", t0, entity=None))
    later = manager.handle_hit(
        hit(manager, "R-DRONE-BATTERY", t0 + timedelta(hours=3), entity=None, zone="garden")
    )
    assert later.kind == "updated" and len(manager.alerts) == 1
    stale = manager.resolve_latched("R-DRONE-BATTERY", None, t0, "older reading")
    assert stale == []  # a reading older than the alert's evidence can't clear it
    [resolved] = manager.resolve_latched(
        "R-DRONE-BATTERY", None, t0 + timedelta(hours=4), "recovered"
    )
    assert resolved.alert.status == AlertStatus.RESOLVED
    assert (
        manager.handle_hit(
            hit(manager, "R-DRONE-BATTERY", t0 + timedelta(hours=5), entity=None)
        ).kind
        == "opened"
    )
    assert first.alert.alert_id == resolved.alert.alert_id


def test_leaving_resolves_zone_alerts_but_not_hazards_or_other_zones(manager, t0) -> None:
    loiter = manager.handle_hit(hit(manager, "R-LOITER-NIGHT", t0, zone="back_door"))
    restricted = manager.handle_hit(hit(manager, "R-RESTRICTED-ZONE-NIGHT", t0, zone="back_door"))
    elsewhere = manager.handle_hit(hit(manager, "R-RESTRICTED-ZONE-NIGHT", t0, zone="garage"))
    fire = manager.handle_hit(hit(manager, "R-FIRE", t0, entity="H1", zone="back_door"))
    changes = manager.resolve_on_leave("P1", "back_door", t0 + timedelta(minutes=1), "left")
    assert {c.alert.alert_id for c in changes} == {loiter.alert.alert_id, restricted.alert.alert_id}
    assert elsewhere.alert.status == AlertStatus.OPEN
    assert manager.resolve_on_leave("H1", "back_door", t0 + timedelta(minutes=1), "x") == []
    assert fire.alert.status == AlertStatus.OPEN  # fire/smoke only expire


def test_expiry_resolves_idle_alerts_but_not_latched_ones(manager, t0) -> None:
    fire = manager.handle_hit(hit(manager, "R-FIRE", t0, entity="H1", zone="garage")).alert
    battery = manager.handle_hit(hit(manager, "R-DRONE-BATTERY", t0, entity=None)).alert
    assert manager.expire(t0 + timedelta(seconds=600)) == []  # exactly the cooldown: still open
    [change] = manager.expire(t0 + timedelta(seconds=601))
    assert change.alert is fire and fire.note == "no new evidence for 10 min"
    assert battery.status == AlertStatus.OPEN


def test_latched_alerts_are_kept_per_drone(manager, t0) -> None:
    a = manager.handle_hit(
        hit(manager, "R-DRONE-BATTERY", t0, entity=None).model_copy(update={"drone_id": "dock-01"})
    )
    b = manager.handle_hit(
        hit(manager, "R-DRONE-BATTERY", t0, entity=None).model_copy(update={"drone_id": "dock-02"})
    )
    assert a.alert.alert_id != b.alert.alert_id
    manager.resolve_latched("R-DRONE-BATTERY", "dock-01", t0 + timedelta(minutes=1), "ok")
    assert a.alert.status == AlertStatus.RESOLVED and b.alert.status == AlertStatus.OPEN


def test_alerts_persist_and_reload(manager, conn, t0) -> None:
    opened = manager.handle_hit(hit(manager, "R-FIRE", t0, entity="H1", zone="garage"))
    manager.handle_hit(
        hit(manager, "R-FIRE", t0 + timedelta(seconds=30), entity="H1", zone="garage", frames=(2,))
    )
    [loaded] = load_alerts(conn, manager.run_id)
    assert loaded == manager.alerts[opened.alert.alert_id]
    assert loaded.severity == Severity.CRITICAL and loaded.evidence_frame_ids == [1, 2]
