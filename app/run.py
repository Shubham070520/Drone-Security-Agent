"""Command-line replay (task 1.12).

    python -m app.run scenarios/normal_day.yaml [--db data/agent.db] [--speed 10]

Prints the event log. `--speed` is event-seconds per real second; omit it for an instant replay.
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

from app.ingest.clock import ReplayController
from app.ingest.scenario_loader import ScenarioError, load_scenario
from app.perception.parser_rules import Lexicon
from app.pipeline import run_scenario
from app.property import ConfigError, load_property_config
from app.storage import db


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.run", description=__doc__.splitlines()[0])
    parser.add_argument("scenario", type=Path)
    parser.add_argument("--db", default=os.environ.get("DATABASE_PATH", "data/agent.db"))
    parser.add_argument("--property", type=Path, default=Path("config/property.yaml"))
    parser.add_argument("--speed", type=float, default=None, help="omit for instant replay")
    args = parser.parse_args(argv)

    try:
        prop = load_property_config(args.property)
        scenario = load_scenario(args.scenario, prop.tz)
    except (ConfigError, ScenarioError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    conn = db.connect(args.db)
    try:
        result = asyncio.run(
            run_scenario(
                conn, scenario, prop, Lexicon.load(), controller=ReplayController(args.speed)
            )
        )
    finally:
        conn.close()

    print(f"== {scenario.title} (run {result.run_id}, {result.status}) ==")
    for line in result.log:
        print(line)
    print(
        f"-- {result.frames} frames, {result.telemetry} telemetry samples, "
        f"{result.detections} detections, {result.rejected} rejected records -> {args.db}"
    )
    for rec in scenario.rejected:
        print(f"   rejected record #{rec.index}: {rec.reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
