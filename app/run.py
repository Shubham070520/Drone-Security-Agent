"""Command-line replay (task 1.12; agents added in Phase 4).

    python -m app.run scenarios/normal_day.yaml [--db data/agent.db] [--speed 10]
                      [--agents off|live|replay]

Prints the event log, then (with agents) each decision and the summaries. `--speed` is
event-seconds per real second; omit it for an instant replay.
- `--agents off` (default): the deterministic pipeline only, no LLM.
- `--agents live`: real models through OpenRouter (needs OPENROUTER_API_KEY and model IDs).
- `--agents replay`: the scenario's pre-computed recording, no LLM calls.
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

from app.ingest.clock import ReplayController
from app.ingest.scenario_loader import ScenarioError, load_scenario
from app.memory.summaries import load_summaries
from app.perception.parser_rules import Lexicon
from app.pipeline import run_scenario
from app.property import ConfigError, load_property_config
from app.reasoning.agents import build_live_runner, build_replay_runner, checked_registry
from app.reasoning.precomputed import PrecomputedError, load_precomputed
from app.settings import Settings
from app.storage import db
from app.storage.decisions import load_decisions


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.run", description=__doc__.splitlines()[0])
    parser.add_argument("scenario", type=Path)
    parser.add_argument("--db", default=os.environ.get("DATABASE_PATH", "data/agent.db"))
    parser.add_argument("--property", type=Path, default=Path("config/property.yaml"))
    parser.add_argument("--speed", type=float, default=None, help="omit for instant replay")
    parser.add_argument("--agents", choices=["off", "live", "replay"], default="off")
    args = parser.parse_args(argv)

    try:
        prop = load_property_config(args.property)
        scenario = load_scenario(args.scenario, prop.tz)
    except (ConfigError, ScenarioError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    conn = db.connect(args.db)
    lexicon = Lexicon.load()
    try:
        runner, mode = None, "live"
        if args.agents != "off":
            settings = Settings(database_path=Path(args.db))  # type: ignore[call-arg]
            if args.agents == "replay":
                try:
                    runner = build_replay_runner(settings, load_precomputed(scenario.id))
                except PrecomputedError as exc:
                    print(f"error: {exc}", file=sys.stderr)
                    return 2
                mode = "precomputed"
            else:
                if not settings.llm_enabled:
                    print("error: --agents live needs OPENROUTER_API_KEY", file=sys.stderr)
                    return 2
                registry = asyncio.run(checked_registry(settings))
                runner = build_live_runner(settings, conn, lexicon, registry=registry)

        async def go():
            try:
                return await run_scenario(
                    conn,
                    scenario,
                    prop,
                    lexicon,
                    controller=ReplayController(args.speed),
                    agents=runner,
                    mode=mode,
                )
            finally:
                if runner is not None:
                    await runner.aclose()

        result = asyncio.run(go())
        print(f"== {scenario.title} (run {result.run_id}, {result.status}) ==")
        for line in result.log:
            print(line)
        print(
            f"-- {result.frames} frames, {result.telemetry} telemetry samples, "
            f"{result.detections} detections, {result.rejected} rejected records -> {args.db}"
        )
        for rec in scenario.rejected:
            print(f"   rejected record #{rec.index}: {rec.reason}")
        if runner is not None:
            _print_agents(conn, result.run_id)
    finally:
        conn.close()
    return 0


def _print_agents(conn, run_id: int) -> None:
    print("-- agent decisions --")
    for d in load_decisions(conn, run_id):
        if d["workload"] != "decision":
            continue
        what = d["rule_id"] or d["trigger_key"]
        line = f"#{d['id']} {what}: {d['status']} -> {d['outcome']} ({d['model'] or '-'})"
        out = d["output"]
        if out:
            line += f"\n     {out['severity']} {out['action']}: {out['recommendation']}"
        print(line)
    print("-- summaries --")
    for s in load_summaries(conn, run_id):
        flag = f" [check: {s['flagged']}]" if s["flagged"] else ""
        span = f"{s['start_t'][11:16]}-{s['end_t'][11:16]}Z"
        print(f"{s['kind']} {span} {s['status']}: {s['text']}{flag}")
    cost = conn.execute(
        "SELECT COUNT(*) AS n, SUM(cost_usd) AS usd FROM llm_calls WHERE run_id = ?", (run_id,)
    ).fetchone()
    print(f"-- {cost['n']} LLM calls, ${cost['usd'] or 0:.4f} --")


if __name__ == "__main__":
    sys.exit(main())
