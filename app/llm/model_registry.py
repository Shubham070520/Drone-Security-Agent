"""Workload -> model, required capabilities and call settings (architecture §7.2-7.3, task 3.5).

No model is hard-coded: each workload reads its model ID from settings (env). A workload whose
model is unset is disabled (EC-ROUTE-01); the deterministic pipeline never depends on it.
"""

from dataclasses import dataclass, replace
from typing import Any, Literal

from app.settings import Settings

Workload = Literal["extraction", "decision", "summary", "qa", "vision"]
Capability = Literal["tools", "structured_outputs", "image"]

REQUIREMENTS: dict[str, frozenset[Capability]] = {
    "extraction": frozenset({"structured_outputs"}),
    "decision": frozenset({"tools", "structured_outputs"}),
    "summary": frozenset(),
    "qa": frozenset({"tools"}),
    "vision": frozenset({"image"}),
}
# Generous: current models think by default and thinking counts toward the cap (a 400-token
# summary cap cut off two of three live summaries); output is billed only as used.
MAX_OUTPUT_TOKENS = {
    "extraction": 2000,
    "decision": 4000,
    "summary": 2000,
    "qa": 3000,
    "vision": 1000,
}
TEMPERATURE = {"extraction": 0.0, "decision": 0.2, "summary": 0.3, "qa": 0.3, "vision": 0.0}


@dataclass(frozen=True)
class WorkloadConfig:
    workload: str
    model: str
    requires: frozenset[Capability]
    max_output_tokens: int
    temperature: float | None
    escalation_model: str | None = None
    fallback_model: str | None = None
    max_tool_rounds: int = 4


@dataclass(frozen=True)
class CapabilityProblem:
    workload: str
    model: str
    problem: str


def capabilities_of(entry: dict[str, Any]) -> set[Capability]:
    """Capabilities advertised by one entry of OpenRouter's /models catalogue."""
    params = set(entry.get("supported_parameters") or [])
    modalities = set((entry.get("architecture") or {}).get("input_modalities") or [])
    caps: set[Capability] = set()
    if "tools" in params:
        caps.add("tools")
    # JSON-schema output, or at least JSON mode; Pydantic validation is mandatory regardless.
    if "structured_outputs" in params or "response_format" in params:
        caps.add("structured_outputs")
    if "image" in modalities:
        caps.add("image")
    return caps


class ModelRegistry:
    def __init__(self, configs: dict[str, WorkloadConfig]) -> None:
        self._configs = dict(configs)
        self.disabled: dict[str, str] = {}  # workload -> reason
        # Models (primary, escalation or fallback) that don't accept `temperature`.
        self.no_temperature: set[str] = set()

    @classmethod
    def from_settings(cls, settings: Settings) -> "ModelRegistry":
        configs: dict[str, WorkloadConfig] = {}
        for workload in REQUIREMENTS:
            model = settings.workload_model(workload)
            if not model:
                continue
            configs[workload] = WorkloadConfig(
                workload=workload,
                model=model,
                requires=REQUIREMENTS[workload],
                max_output_tokens=MAX_OUTPUT_TOKENS[workload],
                temperature=TEMPERATURE[workload],
                escalation_model=(
                    settings.decision_escalation_model if workload == "decision" else None
                ),
                fallback_model=settings.llm_fallback_model,
                max_tool_rounds=settings.max_tool_rounds,
            )
        registry = cls(configs)
        if not settings.llm_enabled:
            for workload in list(configs):
                registry.disable(workload, "OPENROUTER_API_KEY not set")
        return registry

    def get(self, workload: str) -> WorkloadConfig | None:
        if workload in self.disabled:
            return None
        return self._configs.get(workload)

    def enabled(self, workload: str) -> bool:
        return self.get(workload) is not None

    def configured(self) -> dict[str, WorkloadConfig]:
        return dict(self._configs)

    def disable(self, workload: str, reason: str) -> None:
        self.disabled[workload] = reason

    def check(self, catalogue: list[dict[str, Any]]) -> list[CapabilityProblem]:
        """Compare every configured model (incl. escalation/fallback) with the catalogue."""
        by_id = {entry.get("id"): entry for entry in catalogue}
        problems: list[CapabilityProblem] = []
        for workload, cfg in self._configs.items():
            for model in {cfg.model, cfg.escalation_model, cfg.fallback_model} - {None}:
                entry = by_id.get(model)
                if entry is None:
                    problems.append(CapabilityProblem(workload, model, "not in the catalogue"))
                    continue
                missing = cfg.requires - capabilities_of(entry)
                if missing:
                    problems.append(
                        CapabilityProblem(workload, model, f"missing {', '.join(sorted(missing))}")
                    )
        return problems

    def apply_check(self, catalogue: list[dict[str, Any]]) -> list[CapabilityProblem]:
        """Start-up variant: disable workloads whose primary model fails (EC-ROUTE-02).

        Also drops `temperature` for models that don't list it: with require_parameters a
        sent-but-unsupported parameter matches no provider (Claude 5.5 has no temperature).
        """
        problems = self.check(catalogue)
        for p in problems:
            if p.model == self._configs[p.workload].model:
                self.disable(p.workload, f"{p.model}: {p.problem}")
        by_id = {entry.get("id"): entry for entry in catalogue}
        for workload, cfg in self._configs.items():
            for model in {cfg.model, cfg.escalation_model, cfg.fallback_model} - {None}:
                entry = by_id.get(model)
                if entry is not None and "temperature" not in (
                    entry.get("supported_parameters") or []
                ):
                    self.no_temperature.add(model)  # type: ignore[arg-type]
            if cfg.model in self.no_temperature:
                self._configs[workload] = replace(cfg, temperature=None)
        return problems

    def config_for(self, cfg: WorkloadConfig, model: str) -> WorkloadConfig:
        """`cfg` as used with another model (escalation, fallback): drops `temperature` when
        that model doesn't accept it, so an escalated request still finds a provider."""
        return replace(cfg, temperature=None) if model in self.no_temperature else cfg
