"""FastAPI application: REST + SSE under `/api`, `/healthz`, and the built React dashboard.

Run with `uvicorn app.api.main:app`. The app is built on first access to `app` (not at import
time), so tests can import `create_app` without needing environment variables.

Start-up (task 5.6): check FTS5 and the database path, open one connection (migrations run),
check the configured models against OpenRouter's catalogue (disabling workloads that can't work,
dropping unsupported `temperature`), load the property, rules and scenarios, build the Q&A agent
and the run manager (both guarded by the daily LLM budget), and replay every bundled scenario
in pre-computed mode if the database has no runs yet.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api.limits import DailyLimiter, spent_today
from app.api.routes import ApiState, router
from app.api.runs import RunManager, discover_scenarios
from app.llm.client import OpenRouterClient
from app.llm.model_registry import ModelRegistry
from app.llm.provider import LLMProvider
from app.perception.parser_rules import Lexicon
from app.property import load_property_config
from app.reasoning.agents import build_qa_agent
from app.reasoning.rules import load_rules
from app.settings import Settings, get_settings
from app.storage import db
from app.storage.db import check_fts5, prepare_database_path

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
WEB_DIST = ROOT / "web" / "dist"
SCENARIOS_DIR = ROOT / "scenarios"

CatalogueFetcher = Callable[[], Awaitable[list[dict]]]


def create_app(
    settings: Settings | None = None,
    web_dist: Path | None = WEB_DIST,
    catalogue_fetcher: CatalogueFetcher | None = None,
    *,
    scenarios_dir: Path = SCENARIOS_DIR,
    llm_provider: LLMProvider | None = None,  # tests: a fake LLM instead of OpenRouter
) -> FastAPI:
    settings = settings or get_settings()
    registry = ModelRegistry.from_settings(settings)

    async def fetch_catalogue() -> list[dict]:
        client = OpenRouterClient(None, settings.openrouter_base_url, timeout_s=10, max_retries=0)
        try:
            return await client.list_models()
        finally:
            await client.aclose()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logging.basicConfig(level=settings.log_level)
        check_fts5()
        prepare_database_path(settings.database_path)
        if not settings.llm_enabled and llm_provider is None:
            logger.warning("OPENROUTER_API_KEY not set: running rule-based alerts only")
        elif registry.configured():
            # Capability check (§7.3): disable workloads whose model can't do the job.
            try:
                problems = registry.apply_check(await (catalogue_fetcher or fetch_catalogue)())
                for p in problems:
                    logger.warning("model check: %s %s %s", p.workload, p.model, p.problem)
            except Exception as exc:  # catalogue unreachable: keep config, warn
                logger.warning("model check skipped: %s", exc)

        conn = db.connect(settings.database_path)
        prop = load_property_config(settings.property_config_path)
        lexicon = Lexicon.load()
        rules = load_rules(prop, lexicon)

        def budget_guard() -> str | None:
            if spent_today(conn) >= settings.daily_llm_budget_usd:
                return "today's LLM budget is spent"
            return None

        qa, qa_client = build_qa_agent(
            settings, conn, provider=llm_provider, registry=registry, guard=budget_guard
        )
        runs = RunManager(
            conn,
            settings,
            prop,
            lexicon,
            rules,
            discover_scenarios(scenarios_dir, prop),
            registry=registry,
            provider=llm_provider,
            guard=budget_guard,
        )
        app.state.api = ApiState(
            settings=settings,
            conn=conn,
            prop=prop,
            lexicon=lexicon,
            rules=rules,
            runs=runs,
            qa=qa,
            limiter=DailyLimiter(),
            ask_slots=asyncio.Semaphore(settings.ask_concurrency),
        )
        if settings.seed_on_startup and conn.execute("SELECT 1 FROM runs").fetchone() is None:
            seeded = await runs.seed()
            logger.info("seeded %d pre-computed runs", len(seeded))
        try:
            yield
        finally:
            await runs.shutdown()
            if qa_client is not None:
                await qa_client.aclose()
            conn.commit()
            conn.close()

    app = FastAPI(title="Drone Security Analyst Agent", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.models = registry

    @app.get("/healthz")
    def healthz() -> dict[str, object]:
        return {
            "status": "ok",
            "version": __version__,
            "llm": "enabled" if settings.llm_enabled or llm_provider else "disabled",
        }

    app.include_router(router)

    # Mounted last so API routes take precedence over the static catch-all.
    if web_dist is not None and web_dist.is_dir():
        app.mount("/", StaticFiles(directory=web_dist, html=True), name="web")

    return app


_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    """Build `app` lazily so `uvicorn app.api.main:app` works without import-time side effects."""
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
