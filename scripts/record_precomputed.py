"""Record pre-computed agent runs for the public demo (task 4.8).

    python scripts/record_precomputed.py [scenario_id ...]

Replays each bundled scenario (or the ones named) once with the configured real models, in an
in-memory database, and writes `scenarios/precomputed/<scenario_id>.json`. Re-run it after any
change to a runtime prompt (the files are stamped with prompt versions, EC-PRE-01).
Needs OPENROUTER_API_KEY and the workload model IDs (env or .env). Costs a few cents.
"""

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.ingest.scenario_loader import load_scenario  # noqa: E402
from app.llm.model_registry import ModelRegistry  # noqa: E402
from app.perception.parser_rules import Lexicon  # noqa: E402
from app.pipeline import run_scenario  # noqa: E402
from app.property import load_property_config  # noqa: E402
from app.reasoning.agents import build_live_runner, checked_registry  # noqa: E402
from app.reasoning.precomputed import PrecomputedStore, precomputed_path  # noqa: E402
from app.settings import Settings  # noqa: E402
from app.storage import db  # noqa: E402


async def record(scenario_path: Path, settings: Settings, registry: ModelRegistry) -> None:
    prop = load_property_config(ROOT / "config" / "property.yaml")
    lexicon = Lexicon.load()
    scenario = load_scenario(scenario_path, prop.tz)
    conn = db.connect(":memory:")
    store = PrecomputedStore(scenario.id)
    store.models = {w: c.model for w, c in registry.configured().items()}
    runner = build_live_runner(settings, conn, lexicon, registry=registry, record=store)
    assert runner is not None
    try:
        result = await run_scenario(conn, scenario, prop, lexicon, agents=runner)
    finally:
        await runner.aclose()
    calls = conn.execute(
        "SELECT COUNT(*) AS n, SUM(cost_usd) AS usd, SUM(status != 'ok') AS failed "
        "FROM llm_calls WHERE run_id = ?",
        (result.run_id,),
    ).fetchone()
    store.totals = {
        "llm_calls": calls["n"],
        "failed_calls": calls["failed"] or 0,
        "cost_usd": round(calls["usd"] or 0, 6),
        "alerts": len(result.alerts),
        "agent_errors": runner.errors,
    }
    path = precomputed_path(scenario.id)
    store.save(path)
    statuses = [a["status"] for d in store.decisions.values() for a in d["attempts"]]
    print(
        f"{scenario.id}: {len(store.decisions)} investigations {statuses}, "
        f"{len(store.summaries)} window summaries, {calls['n']} calls "
        f"({calls['failed'] or 0} failed), ${calls['usd'] or 0:.4f} -> {path.relative_to(ROOT)}"
    )
    conn.close()


async def main(names: list[str]) -> int:
    settings = Settings()  # type: ignore[call-arg]
    if not settings.llm_enabled:
        print("error: OPENROUTER_API_KEY is not set", file=sys.stderr)
        return 2
    registry = await checked_registry(settings)  # also drops unsupported temperature
    missing = [w for w in ("decision", "summary", "extraction") if not registry.enabled(w)]
    if missing:  # without them the files would be saved with no agent output at all
        print(
            f"error: no usable model for {', '.join(missing)} "
            "(set DECISION_MODEL, SUMMARY_MODEL and EXTRACTION_MODEL)",
            file=sys.stderr,
        )
        return 2
    if registry.disabled:
        print(f"warning: disabled workloads: {registry.disabled}", file=sys.stderr)
    paths = sorted((ROOT / "scenarios").glob("*.yaml"))
    if names:
        paths = [p for p in paths if p.stem in names]
    for path in paths:
        await record(path, settings, registry)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
