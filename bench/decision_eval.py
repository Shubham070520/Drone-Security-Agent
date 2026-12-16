"""Experiments 8.1, 8.3, 8.4, 8.6: decision models, escalation and prompt versions.

    python -m bench.decision_eval recorded                 # free: score the pre-computed runs
    python -m bench.decision_eval claude-haiku-5.5 gpt-6-luna --max-usd 1.0
    python -m bench.decision_eval claude-sonnet-5.5 --prompt v2

Each configuration replays the five bundled scenarios with real models, in memory. Only the
decision workload is enabled (no summaries, no extractor fallback), so every model sees exactly
the same 21 triggers from the deterministic rule engine. Decisions are scored against
bench/labels/decisions.yaml. A budget guard refuses further calls once `--max-usd` is spent
(across all configurations of one invocation); refused triggers count as failures.
Writes bench/results/decisions_<config>[_<prompt>].json.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from app.ingest.scenario_loader import load_scenario
from app.llm.prompts import decision_agent as decision_prompt
from app.perception.parser_rules import Lexicon
from app.pipeline import run_scenario
from app.property import load_property_config
from app.reasoning.agents import build_live_runner, checked_registry
from app.settings import Settings
from app.storage import db
from bench.common import (
    BENCH_SCENARIOS,
    ROOT,
    bench_scenario_paths,
    load_decision_labels,
    result_key,
    score_decisions,
    write_result,
)

PROMPTS = sorted(v.removeprefix("decision-") for v in decision_prompt.VERSIONS)

HAIKU = "anthropic/claude-haiku-5.5"
SONNET = "anthropic/claude-sonnet-5.5"
OPUS = "anthropic/claude-opus-5.5"
CONFIGS: dict[str, tuple[str, str | None]] = {  # name -> (decision model, escalation model)
    "claude-haiku-5.5": (HAIKU, None),
    "claude-sonnet-5.5": (SONNET, None),
    "claude-opus-5.5": (OPUS, None),
    "gpt-6-luna": ("openai/gpt-6-luna", None),
    "gpt-6.1-sol": ("openai/gpt-6.1-sol", None),
    "gemini-3.5-flash-lite": ("google/gemini-3.5-flash-lite", None),
    "gemini-4-hydrogen": ("google/gemini-4-hydrogen", None),
    "claude-haiku-5.5+opus": (HAIKU, OPUS),
    "claude-sonnet-5.5+opus": (SONNET, OPUS),  # the deployed configuration
}


def collect(conn, scenario: str) -> dict[str, dict]:
    """Final decision per trigger, with the cost and latency of all its attempts."""
    out: dict[str, dict] = {}
    rows = conn.execute(
        "SELECT id, trigger_key, model, status, output, tool_trace, escalation_reason "
        "FROM decisions WHERE workload = 'decision' ORDER BY id"
    ).fetchall()
    for row in rows:
        calls = conn.execute(
            "SELECT COUNT(*) n, SUM(cost_usd) usd, SUM(latency_ms) ms FROM llm_calls "
            "WHERE decision_id = ?",
            (row["id"],),
        ).fetchone()
        key = result_key(scenario, row["trigger_key"])
        prev = out.get(key)
        output = json.loads(row["output"]) if row["output"] else {}
        trace = json.loads(row["tool_trace"]) if row["tool_trace"] else []
        out[key] = {
            "status": row["status"],
            "model": row["model"],
            **{
                k: output.get(k)
                for k in (
                    "action",
                    "severity",
                    "message",
                    "rationale",
                    "recommendation",
                    "evidence_frame_ids",
                )
            },
            "escalated": bool(row["escalation_reason"]) or bool(prev),
            "escalation_reason": row["escalation_reason"],
            "cost_usd": (prev or {}).get("cost_usd", 0) + (calls["usd"] or 0),
            "latency_ms": (prev or {}).get("latency_ms", 0) + (calls["ms"] or 0),
            "calls": (prev or {}).get("calls", 0) + calls["n"],
            "tool_calls": (prev or {}).get("tool_calls", 0)
            + sum(1 for t in trace if isinstance(t, dict) and t.get("tool")),
        }
    return out


def collect_recorded() -> tuple[dict[str, dict], str]:
    """The pre-computed runs (the deployed Sonnet + Opus setup, with summaries and extraction
    on): free to score. Returns the results and the decision prompt they were recorded with."""
    out: dict[str, dict] = {}
    versions: set[str] = set()
    for name in BENCH_SCENARIOS:
        data = json.loads((ROOT / "scenarios" / "precomputed" / f"{name}.json").read_text("utf-8"))
        versions.add(data["stamp"]["prompts"]["decision"])
        for key, entry in data["decisions"].items():
            attempts = entry["attempts"]
            final = attempts[-1]
            dec = final.get("decision") or {}
            usage = [u for a in attempts for u in a.get("usage") or []]
            out[result_key(data["scenario_id"], key)] = {
                "status": final["status"],
                "model": final.get("model"),
                **{
                    k: dec.get(k)
                    for k in (
                        "action",
                        "severity",
                        "message",
                        "rationale",
                        "recommendation",
                        "evidence_frame_ids",
                    )
                },
                "escalated": any(a.get("escalation_reason") for a in attempts),
                "escalation_reason": final.get("escalation_reason"),
                "cost_usd": sum(u.get("cost_usd") or 0 for u in usage),
                "latency_ms": sum(u.get("latency_ms") or 0 for u in usage),
                "calls": len(usage),
                "tool_calls": sum(
                    1 for a in attempts for t in a.get("trace") or [] if t.get("tool")
                ),
            }
    if len(versions) != 1:
        raise SystemExit(f"recordings mix decision prompts {sorted(versions)}: re-record them")
    return out, versions.pop()


class Budget:
    def __init__(self, max_usd: float) -> None:
        self.max_usd = max_usd
        self.spent_before = 0.0  # finished scenarios
        self.conn = None  # the scenario running now

    def spent(self) -> float:
        now = 0.0
        if self.conn is not None:
            now = self.conn.execute("SELECT SUM(cost_usd) FROM llm_calls").fetchone()[0] or 0.0
        return self.spent_before + now

    def guard(self) -> str | None:
        return f"benchmark budget ${self.max_usd} spent" if self.spent() >= self.max_usd else None


async def run_config(name: str, budget: Budget) -> dict[str, dict]:
    model, escalation = CONFIGS[name]
    settings = Settings(  # type: ignore[call-arg]
        decision_model=model,
        decision_escalation_model=escalation,
        extraction_model=None,
        summary_model=None,
        qa_model=None,
        vision_model=None,
        llm_fallback_model=None,
    )
    if not settings.llm_enabled:
        raise SystemExit("OPENROUTER_API_KEY is not set")
    registry = await checked_registry(settings)
    if not registry.enabled("decision"):
        raise SystemExit(f"{name}: {registry.disabled}")
    prop = load_property_config(ROOT / "config" / "property.yaml")
    lexicon = Lexicon.load()
    results: dict[str, dict] = {}
    for path in bench_scenario_paths():
        conn = db.connect(":memory:")
        budget.conn = conn
        runner = build_live_runner(settings, conn, lexicon, registry=registry, guard=budget.guard)
        assert runner is not None
        try:
            await run_scenario(conn, load_scenario(path, prop.tz), prop, lexicon, agents=runner)
        finally:
            await runner.aclose()
        results.update(collect(conn, path.stem))
        budget.spent_before = budget.spent()
        budget.conn = None
        conn.close()
        print(f"  {path.stem}: spent so far ${budget.spent_before:.4f}", flush=True)
    return results


def report(name: str, prompt: str, results: dict[str, dict], source: str = "benchmark") -> Path:
    scored = score_decisions(load_decision_labels(), results)
    s = scored["summary"]
    print(
        f"{name} [{prompt}]: agreement {s['agreement']} (outcome {s['outcome_agreement']}), "
        f"failures {s['failure_rate']}, too low {s['too_low']}, too high {s['too_high']}, "
        f"${s['cost_usd']} (${s['cost_per_trigger_usd']}/trigger), {s['mean_latency_s']} s, "
        f"escalations {s['escalations']}, injection flagged {s['injection_flagged']}"
    )
    suffix = "" if prompt == "decision-v1" else f"_{prompt.removeprefix('decision-')}"
    if source == "recordings":
        suffix += "_recorded"
    return write_result(
        f"decisions_{name}{suffix}",
        {
            "config": name,
            "source": source,
            "models": dict(
                zip(("decision", "escalation"), CONFIGS.get(name, (None, None)), strict=True)
            ),
            "prompt": prompt,
            **scored,
            "raw": results,
        },
    )


async def main(names: list[str], prompt: str, max_usd: float) -> int:
    unknown = [n for n in names if n != "recorded" and n not in CONFIGS]
    if unknown:
        raise SystemExit(f"unknown config(s) {unknown}; choose from recorded, {', '.join(CONFIGS)}")
    decision_prompt.use(f"decision-{prompt}")
    budget = Budget(max_usd)
    for name in names:
        if name == "recorded":
            results, recorded_prompt = collect_recorded()
            path = report("claude-sonnet-5.5+opus", recorded_prompt, results, "recordings")
        else:
            print(f"{name}: running ({decision_prompt.VERSION})", flush=True)
            path = report(name, decision_prompt.VERSION, await run_config(name, budget))
        print(f"-> {path.relative_to(ROOT)}")
        if budget.guard():
            print(f"budget reached (${budget.spent():.4f}); stopping", file=sys.stderr)
            break
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("configs", nargs="+", help=f"recorded, {', '.join(CONFIGS)}")
    ap.add_argument("--prompt", default="v1", choices=PROMPTS)
    ap.add_argument("--max-usd", type=float, default=1.0)
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.configs, a.prompt, a.max_usd)))
