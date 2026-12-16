"""Experiment 8.5: randomised scenario variants, rules only (no LLM, free).

    python -m bench.robustness [--seeds 20]

Each bundled scenario is perturbed in five ways (and all at once), with fixed seeds:
- synonyms:   words swapped for other phrasings the lexicon knows ("truck" -> "pickup"),
- noise:      neutral extra words, odd case and spacing ("CAMERA 2:", ", light rain"),
- jitter:     every timestamp moved by up to +/-2 s (a frame and its telemetry move together),
- swap_pairs: a frame delivered before the telemetry that shares its timestamp,
- duplicates: some frames sent twice,
- combined:   all of the above.
For every run it checks: the run completes (I2); no two alerts for the same rule, entity, zone
and drone are open at once (I1); replaying the variant again gives identical alerts (I3); and
whether the alerts match the unperturbed scenario (same rule and zone, first time within 5 s).
Writes bench/results/robustness.json.
"""

import argparse
import asyncio
import copy
import random
import re
import sys
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

import yaml

from app.ingest.scenario_loader import parse_scenario
from app.perception.parser_rules import Lexicon
from app.pipeline import run_scenario
from app.property import load_property_config
from app.storage import db
from bench.common import ROOT, bench_scenario_paths, write_result

SYNONYMS = {
    "person": ["individual", "figure"],
    "men": ["guys"],
    "people": ["individuals"],
    "truck": ["pickup", "lorry"],
    "car": ["sedan"],
    "van": ["minivan"],
    "dog": ["stray dog"],
    "parcel": ["package"],
    "flames": ["fire"],
    "standing": ["waiting"],
    "walking": ["approaching"],
}
NOISE_PREFIX = ["CAMERA 2: ", "cam2 - ", "", "update: "]
NOISE_SUFFIX = [", light rain", " (low light)", ", wind picking up", " at dusk", ""]
KINDS = ("synonyms", "noise", "jitter", "swap_pairs", "duplicates", "combined")
SHIFT_TOLERANCE_S = 5


def _swap_words(text: str, rng: random.Random) -> str:
    def repl(m: re.Match) -> str:
        word = m.group(0)
        options = SYNONYMS.get(word.lower())
        return rng.choice(options) if options and rng.random() < 0.7 else word

    return re.sub(r"[A-Za-z]+", repl, text)


def _noise(text: str, rng: random.Random) -> str:
    text = rng.choice(NOISE_PREFIX) + text + rng.choice(NOISE_SUFFIX)
    if rng.random() < 0.3:
        text = text.upper()
    if rng.random() < 0.3:
        text = text.replace(" ", "  ", 2)
    return text


def _seconds(event: dict) -> int:
    parts = [int(p) for p in str(event["t"]).split(":")]
    h, m, s = (parts + [0])[:3]
    return int(event.get("day", 0)) * 86400 + h * 3600 + m * 60 + s


def _set_seconds(event: dict, total: int) -> None:
    day, rest = divmod(total, 86400)
    event["t"] = str(timedelta(seconds=rest)).zfill(8)
    event.pop("day", None)
    if day:
        event["day"] = day


def perturb(data: dict, kind: str, rng: random.Random) -> dict:
    out = copy.deepcopy(data)
    events = out["events"]
    kinds = (
        ("synonyms", "noise", "jitter", "swap_pairs", "duplicates")
        if kind == "combined"
        else (kind,)
    )
    for k in kinds:
        if k in ("synonyms", "noise"):
            for e in events:
                if "frame" in e:
                    e["frame"] = (_swap_words if k == "synonyms" else _noise)(e["frame"], rng)
        elif k == "jitter":
            shifts: dict[int, int] = {}
            for e in events:
                t = _seconds(e)
                shifts.setdefault(t, rng.randint(-2, 2))
                _set_seconds(e, t + shifts[t])
        elif k == "swap_pairs":
            for i in range(len(events) - 1):
                a, b = events[i], events[i + 1]
                if "telemetry" in a and "frame" in b and _seconds(a) == _seconds(b):
                    if rng.random() < 0.5:
                        events[i], events[i + 1] = b, a
        elif k == "duplicates":
            out["events"] = events = [
                x
                for e in events
                for x in ([e, copy.deepcopy(e)] if "frame" in e and rng.random() < 0.3 else [e])
            ]
    return out


def _alerts(result) -> list[dict]:
    return [
        {
            "rule": a.rule_id,
            "zone": a.zone,
            "entity": a.entity_id,
            "drone": a.drone_id,
            "first_t": a.first_t,
            "resolved_t": a.resolved_t,
            "message": a.message,
            "hard": a.hard,
        }
        for a in result.alerts
    ]


def overlapping_duplicates(alerts: list[dict]) -> list[str]:
    """I1: two alerts for the same rule/entity/zone/drone may not be open at the same time."""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for a in alerts:
        groups[(a["rule"], a["entity"], a["zone"], a["drone"])].append(a)
    bad = []
    for key, items in groups.items():
        items.sort(key=lambda a: a["first_t"])
        for prev, nxt in zip(items, items[1:], strict=False):
            if prev["resolved_t"] is None or nxt["first_t"] < prev["resolved_t"]:
                bad.append("|".join(str(k) for k in key))
    return bad


def compare(base: list[dict], variant: list[dict]) -> dict:
    """Same alerts as the unperturbed run, by rule and zone, first raised within 5 s?"""
    want = Counter((a["rule"], a["zone"]) for a in base)
    got = Counter((a["rule"], a["zone"]) for a in variant)
    missing = sorted(f"{r}@{z}" for (r, z) in (want - got).elements())
    extra = sorted(f"{r}@{z}" for (r, z) in (got - want).elements())
    # Pair the n-th alert of a rule/zone in the base run with the n-th one in the variant.
    times: dict[tuple, list] = defaultdict(list)
    for a in sorted(base, key=lambda a: a["first_t"]):
        times[(a["rule"], a["zone"])].append(a["first_t"])
    seen: Counter = Counter()
    shifted = set()
    for a in sorted(variant, key=lambda a: a["first_t"]):
        key = (a["rule"], a["zone"])
        n = seen[key]
        seen[key] += 1
        if n < len(times[key]):
            if abs((a["first_t"] - times[key][n]).total_seconds()) > SHIFT_TOLERANCE_S:
                shifted.add(f"{a['rule']}@{a['zone']}")
    return {"missing": missing, "extra": extra, "shifted": sorted(shifted)}


async def _run(data: dict, prop, lexicon) -> list[dict]:
    scenario = parse_scenario(data, prop.tz, source=data["id"])
    conn = db.connect(":memory:")
    try:
        result = await run_scenario(conn, scenario, prop, lexicon)
        if result.status != "completed":
            raise RuntimeError(f"run status {result.status}")
        return _alerts(result)
    finally:
        conn.close()


async def main(seeds: int) -> int:
    prop = load_property_config(ROOT / "config" / "property.yaml")
    lexicon = Lexicon.load()
    paths = bench_scenario_paths()
    rows = []
    for path in paths:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        base = await _run(data, prop, lexicon)
        for kind in KINDS:
            for seed in range(seeds):
                variant = perturb(data, kind, random.Random(f"{data['id']}:{kind}:{seed}"))
                row = {"scenario": data["id"], "kind": kind, "seed": seed}
                try:
                    first = await _run(variant, prop, lexicon)
                    again = await _run(variant, prop, lexicon)
                except Exception as exc:  # I2 broken: record it, keep going
                    rows.append({**row, "crashed": f"{type(exc).__name__}: {exc}"[:300]})
                    continue
                diff = compare(base, first)
                rows.append(
                    {
                        **row,
                        "crashed": None,
                        "i1_violations": overlapping_duplicates(first),
                        "i3_deterministic": [a["message"] for a in first]
                        == [a["message"] for a in again],
                        "same_alerts": not (diff["missing"] or diff["extra"]),
                        "same_timing": not diff["shifted"],
                        **diff,
                    }
                )
    summary = {}
    for kind in (*KINDS, "all"):
        sel = [r for r in rows if kind == "all" or r["kind"] == kind]
        ok = [r for r in sel if not r["crashed"]]
        summary[kind] = {
            "runs": len(sel),
            "crashes": len(sel) - len(ok),
            "i1_violations": sum(bool(r["i1_violations"]) for r in ok),
            "i3_nondeterministic": sum(not r["i3_deterministic"] for r in ok),
            "same_alerts": round(sum(r["same_alerts"] for r in ok) / len(ok), 3) if ok else None,
            "same_timing": round(sum(r["same_timing"] for r in ok) / len(ok), 3) if ok else None,
        }
    failures = Counter(
        f"{r['scenario']}/{r['kind']}: missing {r['missing']} extra {r['extra']}"
        for r in rows
        if not r["crashed"] and not r["same_alerts"]
    )
    for kind, s in summary.items():
        print(f"{kind:11} {s}")
    for text, n in failures.most_common(15):
        print(f"  {n:3}x {text}")
    path = write_result(
        "robustness",
        {
            "seeds": seeds,
            "summary": summary,
            "alert_set_changes": [{"case": t, "runs": n} for t, n in failures.most_common()],
            "crashes": [r for r in rows if r["crashed"]],
            "i1_violations": [r for r in rows if not r["crashed"] and r["i1_violations"]],
        },
    )
    print(f"-> {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seeds", type=int, default=20)
    sys.exit(asyncio.run(main(ap.parse_args().seeds)))
