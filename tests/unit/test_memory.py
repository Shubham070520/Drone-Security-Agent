from datetime import datetime, timedelta

import pytest

from app.memory.dwell import DwellTracker
from app.memory.tracker import Entity, EntityTracker
from app.models import Detection
from app.property import PropertyConfig

F150 = {"type": "vehicle.truck", "colour": "blue", "make": "Ford", "model": "F150"}


def det(**kw) -> Detection:
    return Detection(**{"type": "vehicle.truck", **kw})


@pytest.fixture
def tracker(prop: PropertyConfig) -> EntityTracker:
    return EntityTracker(prop)


def _at(t0: datetime, minutes: float) -> datetime:
    return t0 + timedelta(minutes=minutes)


def test_ec_ent_01_two_identical_vehicles_in_one_frame(tracker, t0) -> None:
    a, b = tracker.observe([det(**F150), det(**F150)], 1, "garage", t0)
    assert a.entity.entity_id != b.entity.entity_id


def test_ec_ent_02_same_attributes_later_is_same_entity(tracker, t0) -> None:
    [first] = tracker.observe([det(**F150)], 1, "garage", t0)
    [later] = tracker.observe([det(**F150)], 2, "gate", _at(t0, 300))
    assert later.entity is first.entity and not later.new_entity


def test_ec_ent_03_fewer_attributes_match_only_if_recent(tracker, t0) -> None:
    [first] = tracker.observe([det(**F150)], 1, "garage", t0)
    [soon] = tracker.observe([det()], 2, "driveway", _at(t0, 5))
    assert soon.entity is first.entity
    [late] = tracker.observe([det()], 3, "driveway", _at(t0, 120))
    assert late.entity is not first.entity


def test_ec_ent_04_conflicting_attribute_is_a_new_entity(tracker, t0) -> None:
    [blue] = tracker.observe([det(**F150)], 1, "garage", t0)
    [black] = tracker.observe([det(**{**F150, "colour": "black"})], 2, "garage", _at(t0, 1))
    assert black.entity is not blue.entity


def test_ec_ent_05_plate_wins_over_colour(tracker, t0) -> None:
    [a] = tracker.observe([det(colour="blue", plate="MH12AB1234")], 1, "gate", t0)
    [b] = tracker.observe([det(colour="black", plate="MH12AB1234")], 2, "gate", _at(t0, 600))
    [c] = tracker.observe([det(colour="blue", plate="KA01ZZ9999")], 3, "gate", _at(t0, 601))
    assert b.entity is a.entity and c.entity is not a.entity


def test_partial_plates_match_full_plates_that_end_with_them(tracker, t0) -> None:
    [van] = tracker.observe(
        [det(type="vehicle.van", colour="white", plate="42", plate_partial=True)], 1, "gate", t0
    )
    [full] = tracker.observe([det(type="vehicle.van", plate="MH14XY0042")], 2, "gate", _at(t0, 300))
    [other] = tracker.observe(
        [det(type="vehicle.van", plate="43", plate_partial=True)], 3, "gate", _at(t0, 301)
    )
    assert full.entity is van.entity and van.entity.plate == "MH14XY0042"
    assert other.entity is not van.entity


def test_ec_ent_06_visit_gap_boundary(tracker, prop, t0) -> None:
    gap = prop.thresholds.visit_gap_s / 60
    tracker.observe([det(**F150)], 1, "garage", t0)
    [same] = tracker.observe([det(**F150)], 2, "garage", _at(t0, gap))
    assert not same.new_visit and same.entity.visits_today == 1
    [new] = tracker.observe([det(**F150)], 3, "garage", _at(t0, 2 * gap + 1))
    assert new.new_visit and new.entity.visits_today == 2


def test_seen_leaving_then_back_is_a_new_visit(tracker, t0) -> None:
    tracker.observe([det(**F150, action="leaving")], 1, "driveway", t0)
    [back] = tracker.observe([det(**F150, action="entering")], 2, "gate", _at(t0, 10))
    assert back.new_visit and back.entity.visits_today == 2


def test_ec_ent_07_visits_today_reset_at_day_boundary(tracker, prop) -> None:
    t = datetime(2026, 12, 15, 23, 50, tzinfo=prop.tz)
    [a] = tracker.observe([det(**F150)], 1, "garage", t)
    tracker.observe([det(**F150, action="leaving")], 2, "garage", t + timedelta(minutes=2))
    [b] = tracker.observe([det(**F150)], 3, "gate", t + timedelta(minutes=5))
    assert b.entity.visits_today == 2
    [c] = tracker.observe([det(**F150)], 4, "gate", t + timedelta(minutes=20))  # 00:10 next day
    assert c.entity is a.entity and c.entity.visits_today == 1
    assert c.entity.today == "2026-12-16"


def test_ec_ent_08_groups_and_individuals_stay_separate(tracker, t0) -> None:
    [group] = tracker.observe([Detection(type="person", count=2)], 1, "gate", t0)
    [single] = tracker.observe([Detection(type="person")], 2, "gate", _at(t0, 1))
    assert group.entity is not single.entity and group.entity.group_size == 2


def test_ec_ent_09_anonymous_people_only_match_recently(tracker, t0) -> None:
    [a] = tracker.observe([Detection(type="person")], 1, "gate", t0)
    [b] = tracker.observe([Detection(type="person")], 2, "gate", _at(t0, 180))
    assert a.entity is not b.entity


def test_anonymous_matches_need_a_recent_sighting(tracker, prop, t0) -> None:
    window = prop.thresholds.anonymous_match_s / 60
    [a] = tracker.observe([Detection(type="person")], 1, "gate", t0)
    [b] = tracker.observe([Detection(type="person")], 2, "gate", _at(t0, window))
    [c] = tracker.observe([Detection(type="person")], 3, "gate", _at(t0, 2 * window + 1))
    assert b.entity is a.entity and c.entity is not a.entity


def test_man_and_woman_are_different_people(tracker, t0) -> None:
    [man] = tracker.observe([Detection(type="person", gender="male")], 1, "gate", t0)
    [woman] = tracker.observe([Detection(type="person", gender="female")], 2, "gate", _at(t0, 0.5))
    [man_again] = tracker.observe([Detection(type="person", gender="male")], 3, "gate", _at(t0, 1))
    [someone] = tracker.observe([Detection(type="person")], 4, "gate", _at(t0, 1.5))
    assert woman.entity is not man.entity and man_again.entity is man.entity
    assert someone.entity in (man.entity, woman.entity)  # unknown gender doesn't conflict


def test_late_sighting_does_not_rewind_memory(tracker, t0) -> None:
    tracker.observe([det(**F150, action="parked")], 1, "garage", _at(t0, 10))
    [late] = tracker.observe([det(**F150, action="leaving")], 2, "driveway", _at(t0, 5))
    e = late.entity
    assert (e.last_seen, e.last_zone, e.last_action) == (_at(t0, 10), "garage", "parked")
    assert not (late.new_visit or late.zone_changed or late.action_changed)
    assert 2 in e.frames_in("driveway")  # still kept as evidence


def test_ec_ent_10_allow_list(tracker, t0) -> None:
    [f150] = tracker.observe([det(**F150)], 1, "garage", t0)
    [van] = tracker.observe([det(type="vehicle.van", colour="white")], 2, "gate", t0)
    assert f150.entity.allow_listed and not van.entity.allow_listed


def test_unchanged_sightings_are_not_noteworthy(tracker, t0) -> None:
    [first] = tracker.observe([det(**F150, action="parked")], 1, "garage", t0)
    [again] = tracker.observe([det(**F150, action="parked")], 2, "garage", _at(t0, 1))
    [moved] = tracker.observe([det(**F150, action="leaving")], 3, "driveway", _at(t0, 2))
    assert first.noteworthy and not again.noteworthy and moved.noteworthy


def test_entity_state_round_trips(tracker, t0) -> None:
    [obs] = tracker.observe([det(**F150, plate="MH12AB1234")], 7, "garage", t0)
    restored = Entity.from_state(obs.entity.to_state())
    assert restored == obs.entity
    reloaded = EntityTracker(tracker.prop, [restored])
    [next_obs] = reloaded.observe([Detection(type="person")], 8, "gate", t0)
    assert next_obs.entity.entity_id == "P1"  # counters continue per category


# -- dwell --------------------------------------------------------------------


def _dwell(prop: PropertyConfig) -> DwellTracker:
    th = prop.thresholds
    return DwellTracker(th.max_gap_s, th.max_unobserved_s)


def _s(t0: datetime, seconds: float) -> datetime:
    return t0 + timedelta(seconds=seconds)


def test_ec_dwell_01_02_threshold_and_single_frame(prop, t0) -> None:
    d = _dwell(prop)
    assert d.observe("P1", "gate", t0)[0] == 0
    d.observe("P1", "gate", _s(t0, 30))
    assert d.observe("P1", "gate", _s(t0, 60))[0] == 60


def test_ec_dwell_03_watched_absence_closes_the_timer(prop, t0) -> None:
    d = _dwell(prop)
    d.observe("P1", "gate", t0)
    assert d.zone_observed("gate", _s(t0, 20), set()) == []  # brief absence tolerated
    closed = d.zone_observed("gate", _s(t0, 50), set())  # > max_gap (45 s) while watched
    assert [c.entity_id for c in closed] == ["P1"]
    assert d.observe("P1", "gate", _s(t0, 60))[0] == 0


def test_ec_dwell_03_gap_beyond_unobserved_cap_restarts(prop, t0) -> None:
    d = _dwell(prop)
    d.observe("P1", "gate", t0)
    assert d.observe("P1", "gate", _s(t0, 200))[0] == 0


def test_ec_dwell_04_moving_zone_closes_the_old_timer(prop, t0) -> None:
    d = _dwell(prop)
    d.observe("P1", "gate", t0)
    seconds, moved = d.observe("P1", "driveway", _s(t0, 30))
    assert seconds == 0 and [m.zone for m in moved] == ["gate"]
    assert d.observe("P1", "gate", _s(t0, 40))[0] == 0


def test_ec_dwell_05_unwatched_time_does_not_end_dwell(prop, t0) -> None:
    d = _dwell(prop)
    d.observe("P1", "gate", t0)
    assert d.observe("P1", "gate", _s(t0, 100))[0] == 100  # drone looked elsewhere meanwhile
