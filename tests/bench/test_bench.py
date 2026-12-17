"""Phase 8 benchmark code: scoring, perturbations and label coverage (no network)."""

import json
import random
from datetime import UTC, datetime, timedelta

import yaml

from bench.common import (
    BENCH_SCENARIOS,
    LATER_SCENARIOS,
    ROOT,
    bench_scenario_paths,
    load_decision_labels,
    load_frame_labels,
    match_frame,
    outcome_of,
    result_key,
    score_decisions,
    score_frames,
    severity_offset,
)
from bench.robustness import KINDS, compare, overlapping_duplicates, perturb

T0 = datetime(2026, 12, 15, 18, 0, tzinfo=UTC)


def test_frame_matching_counts_types_and_attributes() -> None:
    labels = [{"type": "person", "clothing": ["hoodie"], "count": 1}, {"type": "vehicle.car"}]
    preds = [
        {"type": "person", "clothing": ["dark hoodie"], "count": 1},
        {"type": "animal.dog", "clothing": []},
    ]
    m = match_frame(labels, preds)
    assert (m["tp"], m["fp"], m["fn"]) == (1, 1, 1)
    assert (m["attr_ok"], m["attr_n"]) == (2, 2)  # "dark hoodie" counts as a hoodie
    assert m["missed"] == ["vehicle.car"] and m["extra"] == ["animal.dog"]


def test_frame_matching_accepts_alternative_types_and_checks_values() -> None:
    labels = [{"type": ["vehicle.unknown", "vehicle.car"], "plate": "KA05MN9087", "colour": "blue"}]
    m = match_frame(labels, [{"type": "vehicle.car", "plate": "ka05mn9087", "colour": "dark blue"}])
    assert m["tp"] == 1 and m["attr_ok"] == 2
    m = match_frame(labels, [{"type": "vehicle.car", "plate": None, "colour": "red"}])
    assert m["attr_ok"] == 0 and len(m["wrong_attrs"]) == 2


def test_score_frames_reports_empty_scene_false_alarms() -> None:
    rows = [
        {"set": "heldout", "text": "no one here", "objects": [], "pred": [{"type": "person"}]},
        {
            "set": "heldout",
            "text": "a cat",
            "objects": [{"type": "animal.cat"}],
            "pred": [{"type": "animal.cat"}],
        },
    ]
    s = score_frames(rows)["heldout"]
    assert s["precision"] == 0.5 and s["recall"] == 1.0
    assert s["empty_scene_false_alarms"] == "1/1" and s["frames_exactly_right"] == 0.5


def test_outcome_mirrors_how_decisions_are_applied() -> None:
    assert outcome_of("rule|R-X|...", "update_existing") == "keep"
    assert outcome_of("rule|R-X|...", "suppress") == "downgrade"
    assert outcome_of("novelty|object.ladder|...", "update_existing") == "alert"
    assert outcome_of("novelty|object.ladder|...", "suppress") == "no_alert"


def test_severity_offset() -> None:
    assert severity_offset(["HIGH", "CRITICAL"], "HIGH") == 0
    assert severity_offset(["HIGH", "CRITICAL"], "LOW") == -2
    assert severity_offset(["INFO", "LOW"], "HIGH") == 2


def test_score_decisions_counts_missing_and_wrong_answers() -> None:
    labels = [
        {
            "scenario": "s",
            "key": "rule|A",
            "expect": {"outcome": ["keep"], "severity": ["HIGH", "CRITICAL"]},
        },
        {
            "scenario": "s",
            "key": "rule|B",
            "expect": {"outcome": ["keep"], "severity": ["HIGH", "HIGH"]},
        },
        {
            "scenario": "s",
            "key": "novelty|C",
            "expect": {"outcome": ["no_alert"], "severity": ["INFO", "CRITICAL"]},
        },
    ]
    results = {
        result_key("s", "rule|A"): {
            "status": "ok",
            "action": "update_existing",
            "severity": "CRITICAL",
            "recommendation": "send a guard",
            "evidence_frame_ids": [3],
            "cost_usd": 0.01,
        },
        result_key("s", "rule|B"): {
            "status": "ok",
            "action": "update_existing",
            "severity": "MEDIUM",
            "recommendation": "",
            "evidence_frame_ids": [],
            "cost_usd": 0.02,
        },
        result_key("other", "novelty|C"): {"status": "ok", "action": "suppress"},  # not "s"
    }
    s = score_decisions(labels, results)["summary"]
    assert s["agreement"] == round(1 / 3, 3)
    assert s["failure_rate"] == round(1 / 3, 3)  # the novelty trigger had no decision
    assert s["too_low"] == 1 and s["with_recommendation"] == 0.5 and s["cost_usd"] == 0.03


def test_labels_cover_every_frame_and_every_recorded_trigger() -> None:
    frames = load_frame_labels()
    scenario_frames = [
        e["frame"]
        for p in bench_scenario_paths()
        for e in yaml.safe_load(p.read_text(encoding="utf-8"))["events"]
        if "frame" in e
    ]
    assert [f["text"] for f in frames if f["set"] == "scenario"] == scenario_frames
    # Every simulated scenario is either in the labelled set or listed as written after the
    # benchmark; video scenarios are left out. A new scripted scenario must be put in one list.
    simulated = {
        p.stem
        for p in (ROOT / "scenarios").glob("*.yaml")
        if "source_video" not in yaml.safe_load(p.read_text(encoding="utf-8"))
    }
    assert not set(BENCH_SCENARIOS) & set(LATER_SCENARIOS)
    assert simulated == set(BENCH_SCENARIOS) | set(LATER_SCENARIOS)
    recorded = set()
    for name in BENCH_SCENARIOS:
        data = json.loads((ROOT / "scenarios" / "precomputed" / f"{name}.json").read_text("utf-8"))
        recorded |= {result_key(data["scenario_id"], key) for key in data["decisions"]}
    labelled = [result_key(t["scenario"], t["key"]) for t in load_decision_labels()]
    assert len(labelled) == len(set(labelled)) == 21
    assert recorded == set(labelled)


def test_perturbations_are_seeded_and_keep_the_scenario_loadable() -> None:
    data = yaml.safe_load((ROOT / "scenarios" / "night_intrusion.yaml").read_text("utf-8"))
    for kind in KINDS:
        a = perturb(data, kind, random.Random(1))
        b = perturb(data, kind, random.Random(1))
        assert a == b and a["events"]
    jittered = perturb(data, "jitter", random.Random(3))["events"]
    assert all(len(e["t"]) == 8 for e in jittered)  # still HH:MM:SS
    assert perturb(data, "synonyms", random.Random(0)) != data  # "person" has synonyms


def test_overlap_check_and_alert_comparison() -> None:
    a = {
        "rule": "R",
        "entity": "P1",
        "zone": "gate",
        "drone": None,
        "first_t": T0,
        "resolved_t": T0 + timedelta(minutes=1),
    }
    later = {**a, "first_t": T0 + timedelta(minutes=2), "resolved_t": None}
    overlapping = {**a, "first_t": T0 + timedelta(seconds=30)}
    assert overlapping_duplicates([a, later]) == []
    assert overlapping_duplicates([a, overlapping]) == ["R|P1|gate|None"]
    diff = compare([a], [{**a, "first_t": T0 + timedelta(seconds=30)}])
    assert diff == {"missing": [], "extra": [], "shifted": ["R@gate"]}
