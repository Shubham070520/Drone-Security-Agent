"""LLM extractor: the fallback detection parser (architecture §4.2, task 4.6).

Called only when the lexicon parser finds nothing in a non-empty description that isn't just an
"all clear" report (EC-PARSE-12). Output is validated with Pydantic (one repair, EC-PARSE-13),
then filtered: an object is kept only if its `evidence` words really occur in the description
(EC-PARSE-14), its type is mapped onto the lexicon's types, and its confidence is capped so an
LLM-read object never outranks a lexicon match.
"""

import re

from pydantic import BaseModel, Field

from app.llm.model_router import ModelRouter
from app.llm.prompts import data_block
from app.llm.prompts import extraction as prompt
from app.llm.provider import LLMProvider, LLMRequest, system, user
from app.llm.response_validator import complete_validated, strict_schema_for
from app.models import Detection
from app.perception.parser_rules import Lexicon, normalise

MAX_LLM_CONFIDENCE = 0.8
MAX_OBJECTS = 20
# A description made only of these words says the scene is empty: no LLM call (decision).
_CLEAR_WORDS = re.compile(
    r"\b(clear|quiet|empty|nobody|no one|nothing|closed|calm|deserted|no activity|no movement)\b"
)


class ExtractedObject(BaseModel):
    type: str
    colour: str | None
    make: str | None
    model: str | None
    plate: str | None
    clothing: list[str] = Field(max_length=5)
    action: str | None
    count: int = Field(ge=1, le=100)
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: str = Field(max_length=200)


class ExtractionOutput(BaseModel):
    detections: list[ExtractedObject] = Field(max_length=MAX_OBJECTS)


EXTRACTION_SCHEMA = strict_schema_for(ExtractionOutput)


def worth_extracting(description: str) -> bool:
    """Non-empty and not an "all clear" report such as "driveway clear" or "garden quiet"."""
    text = normalise(description).strip()
    return bool(text) and not _CLEAR_WORDS.search(text)


def to_detections(
    out: ExtractionOutput, description: str, lexicon: Lexicon
) -> tuple[list[Detection], list[str]]:
    """Keep only grounded objects; returns (detections, reasons for anything dropped)."""
    text = normalise(description)
    kept: list[Detection] = []
    dropped: list[str] = []
    for obj in out.detections:
        evidence = " ".join(normalise(obj.evidence).split())
        if not evidence or evidence not in " ".join(text.split()):
            dropped.append(f"{obj.type}: evidence {obj.evidence!r} not in the description")
            continue
        type_ = (
            obj.type if obj.type in lexicon.types else lexicon.lookup_type(obj.type) or "unknown"
        )
        kept.append(
            Detection(
                type=type_,
                colour=obj.colour,
                make=obj.make,
                model=obj.model,
                plate=obj.plate,
                clothing=tuple(obj.clothing),
                action=obj.action,
                count=obj.count,
                confidence=min(obj.confidence, MAX_LLM_CONFIDENCE),
                text=obj.evidence,
            )
        )
    return kept, dropped


class LLMExtractor:
    def __init__(self, provider: LLMProvider, router: ModelRouter, lexicon: Lexicon) -> None:
        self.provider = provider
        self.router = router
        self.lexicon = lexicon

    async def extract(
        self, description: str, *, run_id: int | None = None
    ) -> tuple[list[Detection], dict]:
        """Returns (detections, info for the trace). Any failure -> no detections."""
        inv = self.router.start("extraction")
        if inv is None:
            return [], {"status": "disabled"}
        request = LLMRequest(
            model=inv.model,
            messages=[
                system(prompt.system_prompt(sorted(self.lexicon.types))),
                user(data_block("frame", description)),
            ],
            workload="extraction",
            response_schema=EXTRACTION_SCHEMA,
            max_output_tokens=inv.config.max_output_tokens,
            temperature=inv.config.temperature,
            fallback_models=(inv.config.fallback_model,) if inv.config.fallback_model else (),
            run_id=run_id,
        )
        try:
            result = await complete_validated(self.provider, request, ExtractionOutput)
        except Exception as exc:  # LLMError or anything else: the frame is indexed as text only
            return [], {"status": "llm_unavailable", "error": str(exc)[:200], "model": inv.model}
        if result.value is None:
            return [], {"status": "invalid_output", "error": result.error, "model": inv.model}
        detections, dropped = to_detections(result.value, description, self.lexicon)
        return detections, {
            "status": "ok",
            "model": inv.model,
            "repaired": result.repaired,
            "dropped": dropped,
        }
