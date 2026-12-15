"""Model choice, pinning and escalation (architecture §7.4, task 3.6).

- An **investigation** (one decision-agent run or one Q&A question) pins its model at the start;
  every tool round uses the same model and the full history (EC-ROUTE-05).
- Fallback to another model is allowed only **before the first response** (EC-ROUTE-06).
- Escalation never swaps a model mid-way: it starts a **new** investigation on the stronger model
  (EC-ROUTE-03/04).
- A response from a different model than the pinned one is flagged (EC-LLM-09).
"""

import itertools
from dataclasses import dataclass, field

from app.llm.model_registry import ModelRegistry, WorkloadConfig

EscalationReason = str  # "hard_critical" | "validation_failed" | "round_cap"
ESCALATION_REASONS = frozenset({"hard_critical", "validation_failed", "round_cap"})

_ids = itertools.count(1)


@dataclass
class Investigation:
    id: int
    workload: str
    model: str
    config: WorkloadConfig
    escalated: bool = False
    escalation_reason: str | None = None
    responses: int = 0  # model turns received so far
    models_seen: list[str] = field(default_factory=list)


class ModelRouter:
    def __init__(self, registry: ModelRegistry) -> None:
        self.registry = registry

    def start(self, workload: str) -> Investigation | None:
        cfg = self.registry.get(workload)
        if cfg is None:
            return None  # workload disabled: callers keep the deterministic result
        return Investigation(next(_ids), workload, cfg.model, cfg)

    def can_escalate(self, inv: Investigation) -> bool:
        target = inv.config.escalation_model
        return bool(target) and target != inv.model and not inv.escalated

    def escalate(self, inv: Investigation, reason: EscalationReason) -> Investigation | None:
        """A *new* investigation on the escalation model, or None if there is none to use."""
        if reason not in ESCALATION_REASONS:
            raise ValueError(f"unknown escalation reason {reason!r}")
        if not self.can_escalate(inv):
            return None
        target: str = inv.config.escalation_model  # type: ignore[assignment]
        return Investigation(
            next(_ids),
            inv.workload,
            target,
            self.registry.config_for(inv.config, target),
            escalated=True,
            escalation_reason=reason,
        )

    def fallback(self, inv: Investigation) -> Investigation | None:
        """Switch model only if nothing has been received yet (EC-ROUTE-06)."""
        target = inv.config.fallback_model
        if inv.responses > 0 or not target or target == inv.model:
            return None
        return Investigation(
            next(_ids),
            inv.workload,
            target,
            self.registry.config_for(inv.config, target),
            inv.escalated,
        )

    @staticmethod
    def record_response(inv: Investigation, model: str) -> bool:
        """Count a model turn; returns False if it came from a different model than pinned."""
        inv.responses += 1
        inv.models_seen.append(model)
        return model_matches(inv.model, model)


def model_matches(pinned: str, answered: str) -> bool:
    """OpenRouter may answer with a dated variant of the pinned slug ("...-20261201")."""
    if not answered:
        return True  # nothing reported; can't prove a mismatch
    return answered == pinned or answered.startswith((pinned + "-", pinned + ":"))
