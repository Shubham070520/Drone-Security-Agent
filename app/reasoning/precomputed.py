"""Pre-computed agent runs for the public demo (architecture §11, task 4.8).

`scripts/record_precomputed.py` replays each bundled scenario once with real models and records
what the agents produced (decisions with their tool traces and usage, extractions, summaries).
The demo then replays those recordings without any LLM call.

Recordings are matched by stable keys (trigger key, frame text, window start), never by alert or
run IDs, which differ between databases. Each file is stamped with the prompt and schema
versions; a file with a different stamp is refused and must be re-recorded (EC-PRE-01). A
trigger with no recording keeps its template alert and says so in the trace (EC-PRE-02).
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.llm.prompts import PROMPT_VERSIONS

SCHEMA_VERSION = 1
PRECOMPUTED_DIR = Path(__file__).resolve().parents[2] / "scenarios" / "precomputed"


class PrecomputedError(ValueError):
    """A recording can't be used (missing, unreadable, or recorded with other prompts)."""


def current_stamp() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "prompts": dict(PROMPT_VERSIONS)}


@dataclass
class PrecomputedStore:
    scenario_id: str
    stamp: dict[str, Any] = field(default_factory=current_stamp)
    models: dict[str, str | None] = field(default_factory=dict)
    # trigger key -> {"trigger_alert_id": int | None, "attempts": [attempt dicts]}
    decisions: dict[str, dict[str, Any]] = field(default_factory=dict)
    # normalised frame text -> {"detections": [Detection dicts], "info": {...}}
    extractions: dict[str, dict[str, Any]] = field(default_factory=dict)
    # window start (db time) -> {"status", "text", "model"}
    summaries: dict[str, dict[str, Any]] = field(default_factory=dict)
    video: dict[str, Any] | None = None
    totals: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "stamp": self.stamp,
            "models": self.models,
            "totals": self.totals,
            "decisions": self.decisions,
            "extractions": self.extractions,
            "summaries": self.summaries,
            "video": self.video,
        }

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self.to_json(), ensure_ascii=False, indent=1, default=str)
        path.write_text(text + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "PrecomputedStore":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PrecomputedError(f"{path}: cannot read recording: {exc}") from exc
        stamp = data.get("stamp")
        if stamp != current_stamp():
            raise PrecomputedError(
                f"{path}: recorded with {stamp}, but the code is at {current_stamp()}; "
                "re-record it with scripts/record_precomputed.py"
            )
        return cls(
            scenario_id=data["scenario_id"],
            stamp=stamp,
            models=data.get("models") or {},
            decisions=data.get("decisions") or {},
            extractions=data.get("extractions") or {},
            summaries=data.get("summaries") or {},
            video=data.get("video"),
            totals=data.get("totals") or {},
        )


def precomputed_path(scenario_id: str, directory: Path = PRECOMPUTED_DIR) -> Path:
    return directory / f"{scenario_id}.json"


def load_precomputed(scenario_id: str, directory: Path = PRECOMPUTED_DIR) -> PrecomputedStore:
    path = precomputed_path(scenario_id, directory)
    if not path.exists():
        raise PrecomputedError(f"no recording for scenario {scenario_id!r} at {path}")
    return PrecomputedStore.load(path)
