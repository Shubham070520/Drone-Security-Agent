"""Experiment 8.2: lexicon parser vs LLM extractor on labelled frames.

    python -m bench.parser_eval                       # lexicon only (free)
    python -m bench.parser_eval --llm anthropic/claude-haiku-5.5 openai/gpt-6-luna

Three systems are scored per model:
- lexicon: the rule parser alone (what every frame goes through),
- llm: the extractor alone, called on every frame (to compare raw ability),
- hybrid: what is deployed: the lexicon, and the extractor only where the lexicon found nothing
  and the frame isn't an "all clear" report. Built from the two runs above, no extra calls.
Writes bench/results/parser.json (merged with earlier runs of other models).
"""

import argparse
import asyncio
import sys
import time

from app.llm.model_router import ModelRouter
from app.perception.parser_llm import LLMExtractor, worth_extracting
from app.perception.parser_rules import DetectionParser, Lexicon
from app.property import load_property_config
from app.reasoning.agents import _provider, checked_registry
from app.settings import Settings
from app.storage import db
from bench.common import (
    ROOT,
    detection_dict,
    load_frame_labels,
    read_result,
    score_frames,
    write_result,
)


def lexicon_preds(frames: list[dict], lexicon: Lexicon) -> tuple[list[list[dict]], float]:
    prop = load_property_config(ROOT / "config" / "property.yaml")
    parser = DetectionParser(lexicon, zone_aliases=prop.zone_aliases())  # as in the pipeline
    started = time.perf_counter()
    preds = [[detection_dict(d) for d in parser.parse(f["text"]).detections] for f in frames]
    per_frame_ms = (time.perf_counter() - started) * 1000 / len(frames)
    return preds, per_frame_ms


async def llm_preds(frames: list[dict], model: str, lexicon: Lexicon) -> tuple[list, dict]:
    settings = Settings(extraction_model=model)  # type: ignore[call-arg]
    registry = await checked_registry(settings)
    if not registry.enabled("extraction"):
        raise SystemExit(f"{model}: extraction disabled: {registry.disabled.get('extraction')}")
    conn = db.connect(":memory:")
    llm, client = _provider(settings, conn, None)
    extractor = LLMExtractor(llm, ModelRouter(registry), lexicon)
    preds, statuses = [], []
    try:
        for f in frames:
            dets, info = await extractor.extract(f["text"])
            preds.append([detection_dict(d) for d in dets])
            statuses.append(info.get("status"))
    finally:
        if client is not None:
            await client.aclose()
    calls = conn.execute(
        "SELECT COUNT(*) n, SUM(cost_usd) usd, AVG(latency_ms) ms, SUM(status != 'ok') failed "
        "FROM llm_calls"
    ).fetchone()
    conn.close()
    usage = {
        "calls": calls["n"],
        "failed_calls": calls["failed"] or 0,
        "invalid_outputs": statuses.count("invalid_output"),
        "cost_usd": round(calls["usd"] or 0, 5),
        "cost_per_1000_frames_usd": round((calls["usd"] or 0) / len(frames) * 1000, 3),
        "mean_latency_ms": round(calls["ms"] or 0),
    }
    return preds, usage


def _score(frames: list[dict], preds: list[list[dict]]) -> dict:
    return score_frames([{**f, "pred": p} for f, p in zip(frames, preds, strict=True)])


async def main(models: list[str]) -> int:
    frames = load_frame_labels()
    lexicon = Lexicon.load()
    lex, lex_ms = lexicon_preds(frames, lexicon)
    previous = read_result("parser") or {}
    systems = {k: v for k, v in (previous.get("systems") or {}).items() if k != "lexicon"}
    systems["lexicon"] = {
        "scores": _score(frames, lex),
        "usage": {"cost_usd": 0, "mean_latency_ms": round(lex_ms, 3)},
    }
    print(f"lexicon: {_line(systems['lexicon']['scores'])}")
    for model in models:
        preds, usage = await llm_preds(frames, model, lexicon)
        hybrid = [
            lp if lp else (pp if worth_extracting(f["text"]) else [])
            for f, lp, pp in zip(frames, lex, preds, strict=True)
        ]
        fallback_frames = sum(
            1 for f, lp in zip(frames, lex, strict=True) if not lp and worth_extracting(f["text"])
        )
        systems[f"llm:{model}"] = {"scores": _score(frames, preds), "usage": usage}
        systems[f"hybrid:{model}"] = {
            "scores": _score(frames, hybrid),
            "usage": {"llm_calls_needed": fallback_frames, "of_frames": len(frames)},
        }
        print(f"llm:{model}: {_line(systems[f'llm:{model}']['scores'])} ${usage['cost_usd']}")
        print(f"hybrid:{model}: {_line(systems[f'hybrid:{model}']['scores'])}")
    path = write_result("parser", {"frames": len(frames), "systems": systems})
    print(f"-> {path.relative_to(ROOT)}")
    return 0


def _line(scores: dict) -> str:
    return "  ".join(
        f"{s}: P={scores[s]['precision']} R={scores[s]['recall']} "
        f"attr={scores[s]['attribute_accuracy']} exact={scores[s]['frames_exactly_right']}"
        for s in ("scenario", "heldout")
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--llm", nargs="*", default=[], help="extraction models to compare")
    sys.exit(asyncio.run(main(ap.parse_args().llm)))
