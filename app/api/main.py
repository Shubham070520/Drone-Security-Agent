"""FastAPI application: REST API under `/api`, `/healthz`, and the built React dashboard.

Run with `uvicorn app.api.main:app`. The app is built on first access to `app` (not at import
time), so tests can import `create_app` without needing environment variables.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.settings import Settings, get_settings
from app.storage.db import check_fts5, prepare_database_path

logger = logging.getLogger(__name__)

WEB_DIST = Path(__file__).resolve().parents[2] / "web" / "dist"


def create_app(settings: Settings | None = None, web_dist: Path | None = WEB_DIST) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logging.basicConfig(level=settings.log_level)
        check_fts5()
        prepare_database_path(settings.database_path)
        if not settings.llm_enabled:
            logger.warning("OPENROUTER_API_KEY not set: running rule-based alerts only")
        yield

    app = FastAPI(title="Drone Security Analyst Agent", version=__version__, lifespan=lifespan)
    app.state.settings = settings

    @app.get("/healthz")
    def healthz() -> dict[str, object]:
        return {
            "status": "ok",
            "version": __version__,
            "llm": "enabled" if settings.llm_enabled else "disabled",
        }

    api = APIRouter(prefix="/api")

    @api.get("/version")
    def version() -> dict[str, str]:
        return {"version": __version__}

    app.include_router(api)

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
