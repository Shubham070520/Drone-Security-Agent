"""Check configured OpenRouter model IDs against the live catalogue (task 3.10).

    python scripts/check_models.py                      # models from env / .env
    python scripts/check_models.py --catalogue cat.json # offline, from a saved /models response

Exit code 0 when every configured model exists and has what its workload needs
(tools / structured outputs / image input), 1 otherwise, 2 if the catalogue can't be read.
The catalogue is public, so no API key is needed.
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.llm.client import LLMError, OpenRouterClient  # noqa: E402
from app.llm.model_registry import ModelRegistry, capabilities_of  # noqa: E402
from app.settings import Settings  # noqa: E402


async def fetch_catalogue(base_url: str) -> list[dict]:
    client = OpenRouterClient(None, base_url)
    try:
        return await client.list_models()
    finally:
        await client.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--catalogue", type=Path, help="saved /models JSON instead of fetching")
    args = parser.parse_args(argv)

    settings = Settings(database_path=os.environ.get("DATABASE_PATH", "data/agent.db"))  # type: ignore[call-arg]
    registry = ModelRegistry.from_settings(settings)
    if not registry.configured():
        print("No workload models configured (EXTRACTION_MODEL, DECISION_MODEL, ...).")
        return 1
    try:
        if args.catalogue:
            catalogue = json.loads(args.catalogue.read_text(encoding="utf-8"))["data"]
        else:
            catalogue = asyncio.run(fetch_catalogue(settings.openrouter_base_url))
    except (OSError, KeyError, ValueError, LLMError) as exc:
        print(f"Could not read the model catalogue: {exc}")
        return 2

    by_id = {m.get("id"): m for m in catalogue}
    for workload, cfg in registry.configured().items():
        for role, model in (
            ("model", cfg.model),
            ("escalation", cfg.escalation_model),
            ("fallback", cfg.fallback_model),
        ):
            if not model:
                continue
            entry = by_id.get(model)
            caps = ", ".join(sorted(capabilities_of(entry))) if entry else "NOT FOUND"
            needs = ", ".join(sorted(cfg.requires)) or "-"
            print(f"{workload:11s} {role:10s} {model:40s} needs [{needs}] has [{caps}]")
    problems = registry.check(catalogue)
    for p in problems:
        print(f"PROBLEM {p.workload}: {p.model} {p.problem}")
    print("OK" if not problems else f"{len(problems)} problem(s)")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
