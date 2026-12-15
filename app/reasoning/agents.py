"""Build the agents from settings (one place, used by the CLI, the recorder and the API).

- `build_live_runner`: real models through OpenRouter (or any `LLMProvider`, e.g. a stub);
  every request is recorded in `llm_calls`.
- `build_replay_runner`: replays a pre-computed recording, no model calls.
- `build_qa_agent`: the read-only Q&A agent.
Without an OpenRouter key (and no provider given) there are no live agents: the deterministic
pipeline runs alone (EC-DEP-06).
"""

import logging
import sqlite3
from collections.abc import Callable

from app.llm.client import LLMError, OpenRouterClient
from app.llm.model_registry import ModelRegistry
from app.llm.model_router import ModelRouter
from app.llm.provider import LLMProvider, LLMRequest, LLMResponse, OpenRouterProvider
from app.llm.recorder import RecordingProvider
from app.memory.summaries import Summariser
from app.perception.parser_llm import LLMExtractor
from app.perception.parser_rules import Lexicon
from app.reasoning.agent_runner import AgentRunner, LiveBackend, ReplayBackend, RunnerConfig
from app.reasoning.decision_agent import DecisionAgent
from app.reasoning.precomputed import PrecomputedStore
from app.reasoning.qa_agent import QAAgent
from app.settings import Settings

logger = logging.getLogger(__name__)


async def checked_registry(settings: Settings) -> ModelRegistry:
    """Registry checked against OpenRouter's public catalogue: workloads whose model is missing
    or lacks a capability are disabled, and unsupported `temperature` is dropped (Phase 3 live
    finding). If the catalogue can't be reached, the unchecked registry is returned."""
    registry = ModelRegistry.from_settings(settings)
    client = OpenRouterClient(None, settings.openrouter_base_url, max_retries=1)
    try:
        for p in registry.apply_check(await client.list_models()):
            logger.warning("model check: %s: %s: %s", p.workload, p.model, p.problem)
    except Exception as exc:
        logger.warning("model catalogue unreachable (%s); models not checked", exc)
    finally:
        await client.aclose()
    return registry


def runner_config(settings: Settings, *, background: bool = False) -> RunnerConfig:
    return RunnerConfig(
        summary_window_s=settings.summary_window_s,
        decision_triggers_per_min=settings.decision_triggers_per_min,
        novelty_triggers_per_window=settings.novelty_triggers_per_window,
        concurrency=settings.agent_concurrency,
        background=background,
    )


Guard = Callable[[], str | None]  # returns a reason to refuse the call, or None


class GuardedProvider:
    """Refuses requests while `guard` gives a reason (e.g. the daily LLM budget is spent), as
    an `LLMError("credits")`: agents fail cleanly and template alerts stand (EC-API-08)."""

    def __init__(self, inner: LLMProvider, guard: Guard) -> None:
        self.inner = inner
        self.guard = guard

    async def complete(self, request: LLMRequest) -> LLMResponse:
        reason = self.guard()
        if reason:
            raise LLMError("credits", reason)
        return await self.inner.complete(request)


def _provider(
    settings: Settings,
    conn: sqlite3.Connection,
    provider: LLMProvider | None,
    guard: Guard | None = None,
) -> tuple[LLMProvider, OpenRouterClient | None]:
    client = None
    if provider is None:
        client = OpenRouterClient(
            settings.openrouter_api_key,
            settings.openrouter_base_url,
            timeout_s=settings.llm_timeout_s,
            max_retries=settings.llm_max_retries,
        )
        provider = OpenRouterProvider(client, data_collection=settings.llm_data_collection)
    if guard is not None:
        provider = GuardedProvider(provider, guard)
    return RecordingProvider(provider, conn), client  # a refused call is still logged (I6)


def build_live_runner(
    settings: Settings,
    conn: sqlite3.Connection,
    lexicon: Lexicon,
    *,
    provider: LLMProvider | None = None,
    registry: ModelRegistry | None = None,
    record: PrecomputedStore | None = None,
    background: bool = False,
    guard: Guard | None = None,
) -> AgentRunner | None:
    if provider is None and not settings.llm_enabled:
        return None
    registry = registry or ModelRegistry.from_settings(settings)
    router = ModelRouter(registry)
    llm, client = _provider(settings, conn, provider, guard)
    backend = LiveBackend(
        router,
        DecisionAgent(llm, router, max_rounds=settings.max_tool_rounds),
        LLMExtractor(llm, router, lexicon),
        Summariser(llm, router),
        close=client.aclose if client is not None else None,
    )
    return AgentRunner(backend, runner_config(settings, background=background), record=record)


def build_replay_runner(
    settings: Settings, store: PrecomputedStore, *, background: bool = False
) -> AgentRunner:
    return AgentRunner(ReplayBackend(store), runner_config(settings, background=background))


def build_qa_agent(
    settings: Settings,
    conn: sqlite3.Connection,
    *,
    provider: LLMProvider | None = None,
    registry: ModelRegistry | None = None,
    guard: Guard | None = None,
) -> tuple[QAAgent, OpenRouterClient | None]:
    """Returns the agent and the HTTP client to close (None when a provider was given)."""
    if provider is None and not settings.llm_enabled:
        return QAAgent(None, None), None
    router = ModelRouter(registry or ModelRegistry.from_settings(settings))
    llm, client = _provider(settings, conn, provider, guard)
    return QAAgent(llm, router, max_rounds=settings.max_tool_rounds), client
