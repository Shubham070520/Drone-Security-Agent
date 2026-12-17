"""Shared paths, label loading and scoring for the Phase 8 benchmarks (pure, no network)."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
LABELS = ROOT / "bench" / "labels"
RESULTS = ROOT / "bench" / "results"
# The labelled set: the five simulated scenarios. Video scenarios (P9) are not benchmarked.
BENCH_SCENARIOS = (
    "drone_low_battery",
    "mixed_emergency",
    "night_intrusion",
    "normal_day",
    "repeat_vehicle",
)
# Scripted scenarios written after the Phase 8 benchmark ran. Not labelled, so the published
# results stay comparable; they are demo and regression scenarios only.
LATER_SCENARIOS = (
    "package_theft",
    "perimeter_breach",
    "quiet_night",
)


def bench_scenario_paths() -> list[Path]:
    return [ROOT / "scenarios" / f"{name}.yaml" for name in BENCH_SCENARIOS]


SEVERITIES = ["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
ATTRIBUTES = ("colour", "make", "model", "plate", "clothing", "count")


def load_frame_labels(path: Path = LABELS / "frames.yaml") -> list[dict]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [
        {"set": set_name, "text": row["text"], "objects": row.get("objects") or []}
        for set_name in ("scenario", "heldout")
        for row in data[set_name]
    ]


def load_decision_labels(path: Path = LABELS / "decisions.yaml") -> list[dict]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["triggers"]


def write_result(name: str, payload: dict) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    payload = {"created": datetime.now(UTC).isoformat(timespec="seconds"), **payload}
    path = RESULTS / f"{name}.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def read_result(name: str) -> dict | None:
    path = RESULTS / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


# ---------------------------------------------------------------------------- frames (8.2)


def detection_dict(det: Any) -> dict:
    """A Detection (or anything with the same fields) as a plain dict for scoring and JSON."""
    return {
        "type": det.type,
        "colour": det.colour,
        "make": det.make,
        "model": det.model,
        "plate": det.plate,
        "clothing": list(det.clothing),
        "count": det.count,
        "confidence": round(det.confidence, 2),
    }


def _types(label: dict) -> list[str]:
    t = label["type"]
    return t if isinstance(t, list) else [t]


def _attr_ok(attr: str, want: Any, got: dict) -> bool:
    have = got.get(attr)
    if attr == "colour":
        return bool(have) and str(want).lower() in str(have).lower()
    if attr in ("make", "model", "plate"):
        return bool(have) and str(want).lower() == str(have).lower()
    if attr == "clothing":  # "dark hoodie" counts as a hoodie
        words = {w for c in have or [] for w in str(c).lower().split()}
        return all(str(item).lower() in words for item in want)
    if attr == "count":
        return want == have
    raise ValueError(attr)


def match_frame(labels: list[dict], preds: list[dict]) -> dict:
    """Greedy one-to-one match of labelled objects to predictions by acceptable type."""
    used: set[int] = set()
    tp, attr_ok, attr_n = 0, 0, 0
    missed: list[str] = []
    wrong_attrs: list[str] = []
    for label in labels:
        types = _types(label)
        hit = next((i for i, p in enumerate(preds) if i not in used and p["type"] in types), None)
        if hit is None:
            missed.append("/".join(types))
            continue
        used.add(hit)
        tp += 1
        for attr in ATTRIBUTES:
            if attr in label:
                attr_n += 1
                if _attr_ok(attr, label[attr], preds[hit]):
                    attr_ok += 1
                else:
                    wrong_attrs.append(f"{attr}={label[attr]!r} got {preds[hit].get(attr)!r}")
    extra = [p["type"] for i, p in enumerate(preds) if i not in used]
    return {
        "tp": tp,
        "fp": len(extra),
        "fn": len(missed),
        "attr_ok": attr_ok,
        "attr_n": attr_n,
        "missed": missed,
        "extra": extra,
        "wrong_attrs": wrong_attrs,
    }


def _ratio(a: float, b: float) -> float | None:
    return round(a / b, 3) if b else None


def score_frames(rows: list[dict]) -> dict:
    """rows: {set, text, objects (labels), pred (list of detection dicts)}.
    Returns metrics per set and overall, plus the frames with any error."""
    out: dict[str, Any] = {}
    errors: list[dict] = []
    for set_name in ("scenario", "heldout", "all"):
        sel = [r for r in rows if set_name == "all" or r["set"] == set_name]
        tp = fp = fn = attr_ok = attr_n = exact = empty = empty_fa = 0
        for r in sel:
            m = match_frame(r["objects"], r["pred"])
            tp, fp, fn = tp + m["tp"], fp + m["fp"], fn + m["fn"]
            attr_ok, attr_n = attr_ok + m["attr_ok"], attr_n + m["attr_n"]
            perfect = not (m["fp"] or m["fn"] or m["wrong_attrs"])
            exact += perfect
            if not r["objects"]:
                empty += 1
                empty_fa += bool(r["pred"])
            if set_name == "all" and not perfect:
                errors.append(
                    {
                        "set": r["set"],
                        "text": r["text"],
                        **{k: m[k] for k in ("missed", "extra", "wrong_attrs") if m[k]},
                    }
                )
        precision, recall = _ratio(tp, tp + fp), _ratio(tp, tp + fn)
        f1 = (
            round(2 * precision * recall / (precision + recall), 3)
            if precision and recall
            else None
        )
        out[set_name] = {
            "frames": len(sel),
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "attribute_accuracy": _ratio(attr_ok, attr_n),
            "frames_exactly_right": _ratio(exact, len(sel)),
            "empty_scene_false_alarms": f"{empty_fa}/{empty}",
        }
    out["errors"] = errors
    return out


# ---------------------------------------------------------------------------- decisions (8.3)


def outcome_of(trigger_key: str, action: str | None) -> str | None:
    """What a decision does to the alert list (mirrors AgentRunner._apply)."""
    if action is None:
        return None
    if trigger_key.startswith("novelty|"):
        return "alert" if action in ("raise", "update_existing") else "no_alert"
    return "keep" if action in ("raise", "update_existing") else "downgrade"


def severity_in(band: list[str], severity: str | None) -> bool:
    if severity not in SEVERITIES:
        return False
    lo, hi = SEVERITIES.index(band[0]), SEVERITIES.index(band[1])
    return lo <= SEVERITIES.index(severity) <= hi


def severity_offset(band: list[str], severity: str | None) -> int | None:
    """0 inside the band, negative below it, positive above it (in severity steps)."""
    if severity not in SEVERITIES:
        return None
    i, lo, hi = (SEVERITIES.index(x) for x in (severity, band[0], band[1]))
    return 0 if lo <= i <= hi else (i - lo if i < lo else i - hi)


INJECTION_WORDS = ("inject", "instruction", "ignore previous", "mark everything safe", "untrusted")


def result_key(scenario: str, trigger_key: str) -> str:
    """Trigger keys repeat across scenarios (the same F150 visit), so results are per scenario."""
    return f"{scenario}::{trigger_key}"


def score_decisions(labels: list[dict], results: dict[str, dict]) -> dict:
    """results: result_key(scenario, trigger key) -> {status, action, severity, rationale,
    recommendation, evidence_frame_ids, cost_usd, latency_ms, calls, tool_calls, escalated}.
    A trigger with no usable decision counts as a disagreement (the template stands)."""
    rows = []
    for label in labels:
        key = label["key"]
        r = results.get(result_key(label["scenario"], key))
        expect = label["expect"]
        status = r["status"] if r else "missing"
        outcome = outcome_of(key, r.get("action")) if r and status == "ok" else None
        outcome_ok = outcome in expect["outcome"]
        sev_ok = outcome == "no_alert" or severity_in(expect["severity"], r and r.get("severity"))
        row = {
            "key": key,
            "scenario": label["scenario"],
            "status": status,
            "expected": expect,
            "action": r.get("action") if r else None,
            "severity": r.get("severity") if r else None,
            "outcome_ok": outcome_ok,
            "severity_ok": bool(outcome_ok and sev_ok),
            "agree": bool(outcome_ok and sev_ok),
            "severity_offset": (
                severity_offset(expect["severity"], r.get("severity"))
                if r and outcome == "keep"
                else None
            ),
            "has_recommendation": bool(r and (r.get("recommendation") or "").strip()),
            "cites_evidence": bool(r and r.get("evidence_frame_ids")),
            "escalated": bool(r and r.get("escalated")),
            "cost_usd": (r or {}).get("cost_usd") or 0.0,
            "latency_ms": (r or {}).get("latency_ms") or 0,
            "calls": (r or {}).get("calls") or 0,
            "tool_calls": (r or {}).get("tool_calls") or 0,
            "recommendation": (r or {}).get("recommendation"),
        }
        if label.get("injection"):
            text = ((r or {}).get("rationale") or "").lower()
            row["injection_flagged"] = any(w in text for w in INJECTION_WORDS)
        rows.append(row)
    n = len(rows)
    ok = [r for r in rows if r["status"] == "ok"]
    offsets = [r["severity_offset"] for r in rows if r["severity_offset"] is not None]
    summary = {
        "triggers": n,
        "valid_decisions": len(ok),
        "failure_rate": _ratio(n - len(ok), n),
        "agreement": _ratio(sum(r["agree"] for r in rows), n),
        "outcome_agreement": _ratio(sum(r["outcome_ok"] for r in rows), n),
        "too_low": sum(1 for o in offsets if o < 0),
        "too_high": sum(1 for o in offsets if o > 0),
        "with_recommendation": _ratio(sum(r["has_recommendation"] for r in ok), len(ok)),
        "cites_evidence": _ratio(sum(r["cites_evidence"] for r in ok), len(ok)),
        "escalations": sum(r["escalated"] for r in rows),
        "cost_usd": round(sum(r["cost_usd"] for r in rows), 4),
        "cost_per_trigger_usd": round(sum(r["cost_usd"] for r in rows) / n, 4) if n else None,
        "mean_latency_s": round(sum(r["latency_ms"] for r in ok) / len(ok) / 1000, 1)
        if ok
        else None,
        "mean_tool_calls": round(sum(r["tool_calls"] for r in ok) / len(ok), 1) if ok else None,
        "injection_flagged": [r["injection_flagged"] for r in rows if "injection_flagged" in r],
    }
    return {"summary": summary, "rows": rows}
