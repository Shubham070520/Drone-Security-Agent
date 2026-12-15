"""Environment-driven settings (architecture §7.2, §16).

Values come from environment variables, or from a local `.env` file in development.
`DATABASE_PATH` is required (edge case EC-DEP-05). The OpenRouter key is optional: without it
the app runs the deterministic, rule-based path only (EC-DEP-06). The key is a `SecretStr`,
so it never appears in reprs or logs (invariant I5).
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

WORKLOADS = ("extraction", "decision", "summary", "qa", "vision")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Storage
    database_path: Path
    property_config_path: Path = Path("config/property.yaml")

    # LLM gateway (OpenRouter)
    openrouter_api_key: SecretStr | None = None
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    # Model ID per workload, chosen from the live OpenRouter catalogue (D3: benchmark first)
    extraction_model: str | None = None
    decision_model: str | None = None
    summary_model: str | None = None
    qa_model: str | None = None
    decision_escalation_model: str | None = None
    vision_model: str | None = None
    # Used only if a workload's model is unavailable *before* any response (§7.4).
    llm_fallback_model: str | None = None

    # LLM call behaviour
    llm_timeout_s: float = Field(default=60, gt=0)
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    llm_data_collection: Literal["allow", "deny"] = "deny"
    max_tool_rounds: int = Field(default=4, ge=1, le=10)

    # Agents (Phase 4). Times are event time.
    summary_window_s: int = Field(default=900, ge=60)  # rolling summary every 15 min
    decision_triggers_per_min: int = Field(default=6, ge=1)  # EC-ALERT-08
    novelty_triggers_per_window: int = Field(default=3, ge=0)  # EC-AGENT-15
    agent_concurrency: int = Field(default=2, ge=1, le=8)

    # Public-demo limits (architecture §11)
    live_runs_per_client_per_day: int = Field(default=5, ge=0)
    ask_per_client_per_day: int = Field(default=20, ge=0)
    daily_llm_budget_usd: float = Field(default=2.0, ge=0)

    # API (Phase 5)
    max_active_runs: int = Field(default=4, ge=1)  # replays running at the same time
    ask_concurrency: int = Field(default=4, ge=1)  # questions answered at once (EC-QA-07)
    max_question_chars: int = Field(default=2000, ge=10)  # EC-QA-06
    # Proxies in front of the app whose X-Forwarded-For we trust (Railway: 1). 0 = use the
    # socket address and ignore the header, so it can't be spoofed (EC-API-09).
    trusted_proxy_hops: int = Field(default=0, ge=0, le=5)
    # A header the platform's proxy sets to the client's address, trusted over everything else
    # (Railway: X-Real-IP). Only set this behind a proxy that overwrites it.
    client_ip_header: str | None = None
    sse_heartbeat_s: float = Field(default=15.0, gt=0)  # EC-API-05
    seed_on_startup: bool = True  # replay every bundled scenario (pre-computed) into an empty DB

    log_level: str = "INFO"

    @field_validator(
        "openrouter_api_key",
        "extraction_model",
        "decision_model",
        "summary_model",
        "qa_model",
        "decision_escalation_model",
        "vision_model",
        "llm_fallback_model",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        """Treat empty strings (e.g. `OPENROUTER_API_KEY=` in .env) as unset."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def llm_enabled(self) -> bool:
        return self.openrouter_api_key is not None

    def workload_model(self, workload: str) -> str | None:
        if workload not in WORKLOADS:
            raise ValueError(f"unknown workload: {workload}")
        return getattr(self, f"{workload}_model")


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from the environment
