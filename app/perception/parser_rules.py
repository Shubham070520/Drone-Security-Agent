"""Deterministic lexicon/regex detection parser (architecture §4.2, task 1.8).

This is the assignment's AI-generated component: the lexicon (`lexicon.yaml`) and these matching
rules were generated with Claude Code, then reviewed and covered by tests.

How a description is parsed:
1. Normalise: lower-case, drop hyphens inside words ("F-150" -> "f150"), cap the length.
2. Find licence plates with regexes; their words are protected from other matching.
3. Tokenise and match lexicon phrases, longest first (up to 3 words).
4. "Head" tokens are object nouns, model names or vague words ("something"). Adjacent heads merge
   ("pickup truck", "F150 truck").
5. For each head, walk backwards over contiguous modifiers (count, colour, make, filler words) to
   get its attributes; read clothing and action from the words after it, up to the next head.
6. Skip heads that are negated ("no person"), depicted ("poster of a man", "man on a billboard").
7. Lower confidence when the sentence is uncertain ("possibly a person") or the head is vague.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from app.models import Detection

LEXICON_PATH = Path(__file__).with_name("lexicon.yaml")
MAX_CHARS = 2000  # EC-IN-11: longer descriptions are truncated for parsing (stored in full)
MAX_PHRASE_WORDS = 3

DEFAULT_CONFIDENCE = 0.9
UNCERTAIN_CONFIDENCE = 0.5
VAGUE_CONFIDENCE = 0.4

_PREMOD_TAGS = {"count", "collective", "colour", "make", "filler"}
_SENTENCE_END = {".", ";", "!", "?"}
_PLATE_FULL = re.compile(
    r"\b(?:number\s+)?plate\s+(?:number\s+|no\s+)?(?!ending\b)"
    r"([a-z]{2}\s?\d{1,2}\s?[a-z]{0,3}\s?\d{1,4}|(?=[a-z\d]*\d)[a-z\d]{4,12})\b"
)
_PLATE_PARTIAL = re.compile(r"\bplate\s+(?:number\s+)?ending\s+(?:in\s+|with\s+)?([a-z0-9]{1,6})\b")
_TOKEN = re.compile(r"[a-z0-9]+|[.;!?,:()]")
# Clause boundaries that stop a modifier walk: "camera 2: person" is one person, not two (8.5).
_CLAUSE_BREAK = {",", ":", "(", ")"}
# Words that continue a negated list: "no person or vehicle", "neither smoke nor fire".
_NEGATED_LIST_JOINERS = {"or", "nor"}
# Words after which an action word modifies the next noun ("a parked car", "past parked cars").
_ADJECTIVE_ACTION_LEADS = {
    "a", "an", "the", "beside", "near", "by", "past", "behind", "next", "to", "between",
    "with", "of", "from", "toward", "towards", "around", "among", "into", "onto", "at", "in", "on",
}  # fmt: skip


def normalise(text: str) -> str:
    text = text.lower()
    return re.sub(r"(?<=[a-z0-9])-(?=[a-z0-9])", "", text)


class Lexicon:
    """Phrase table compiled from lexicon.yaml."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.phrases: dict[tuple[str, ...], dict[str, Any]] = {}
        self.type_terms: dict[str, str] = {}
        for type_, forms in data["objects"].items():
            for phrase in forms.get("singular", []):
                self._add(phrase, "object", (type_, False))
                self.type_terms[phrase] = type_
            for phrase in forms.get("plural", []):
                self._add(phrase, "object", (type_, True))
                self.type_terms[phrase] = type_
        for entry in data["models"]:
            for phrase in entry["phrases"]:
                self._add(phrase, "model", (entry["make"], entry["model"], entry["type"]))
                self.type_terms[phrase] = entry["type"]
        for kind, tag in (
            ("makes", "make"),
            ("colours", "colour"),
            ("actions", "action"),
            ("counts", "count"),
            ("collectives", "collective"),
            ("clothing", "clothing"),
            ("genders", "gender"),
        ):
            for phrase, value in data[kind].items():
                self._add(phrase, tag, value)
        for kind, tag in (
            ("fillers", "filler"),
            ("negations", "negation"),
            ("depictions", "depiction"),
            ("uncertainty", "uncertain"),
            ("unknown_objects", "unknown"),
            ("places", "place"),
        ):
            for phrase in data.get(kind, []):
                self._add(phrase, tag, phrase)
        self.categories = {t.split(".")[0] for t in data["objects"]} | {"unknown"}
        self.types = set(data["objects"]) | {"unknown"}

    def _add(self, phrase: str, tag: str, value: Any) -> None:
        if not isinstance(phrase, str):
            raise ValueError(
                f"lexicon {tag} entry {phrase!r} is not a string (quote yes/no/on/off in YAML)"
            )
        key = tuple(normalise(phrase).split())
        self.phrases.setdefault(key, {})[tag] = value

    def lookup_type(self, term: str) -> str | None:
        """Map a user term ('truck', 'pickups', 'F150') to a canonical type."""
        return self.type_terms.get(" ".join(normalise(term).split()))

    @classmethod
    def load(cls, path: Path = LEXICON_PATH) -> "Lexicon":
        return cls(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


@dataclass
class _Token:
    words: tuple[str, ...]
    start: int  # char offset in normalised text
    tags: dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return " ".join(self.words)

    @property
    def is_boundary(self) -> bool:
        return self.text in _SENTENCE_END or self.text in _CLAUSE_BREAK

    @property
    def is_sentence_end(self) -> bool:
        return self.text in _SENTENCE_END

    @property
    def is_head(self) -> bool:
        return bool({"object", "model", "unknown"} & self.tags.keys())


@dataclass(frozen=True)
class ParseResult:
    detections: tuple[Detection, ...]
    mentioned_zones: tuple[str, ...] = ()
    truncated: bool = False


class DetectionParser:
    def __init__(self, lexicon: Lexicon, zone_aliases: dict[str, str] | None = None) -> None:
        self.lexicon = lexicon
        self._zone_aliases = {
            tuple(normalise(k).split()): v for k, v in (zone_aliases or {}).items()
        }
        self._zone_max = max((len(k) for k in self._zone_aliases), default=0)

    def parse(self, description: str) -> ParseResult:
        truncated = len(description) > MAX_CHARS
        text = normalise(description[:MAX_CHARS])
        if not text.strip():
            return ParseResult((), (), truncated)
        plates, plate_spans = self._find_plates(text)
        tokens = self._tokenise(text, plate_spans)
        detections = self._detections(tokens, plates)
        return ParseResult(tuple(detections), self._zones(tokens), truncated)

    # -- tokenising ------------------------------------------------------------

    def _find_plates(self, text: str) -> tuple[list[tuple[int, str, bool]], list[tuple[int, int]]]:
        plates: list[tuple[int, str, bool]] = []
        spans: list[tuple[int, int]] = []
        for regex, partial in ((_PLATE_PARTIAL, True), (_PLATE_FULL, False)):
            for m in regex.finditer(text):
                if any(s <= m.start() < e for s, e in spans):
                    continue
                value = m.group(1).replace(" ", "").upper()
                plates.append((m.start(), value, partial))
                spans.append((m.start(), m.end()))
        return plates, spans

    def _tokenise(self, text: str, plate_spans: list[tuple[int, int]]) -> list[_Token]:
        raw = [(m.group(), m.start()) for m in _TOKEN.finditer(text)]
        tokens: list[_Token] = []
        i = 0
        while i < len(raw):
            word, start = raw[i]
            if any(s <= start < e for s, e in plate_spans):
                tokens.append(_Token((word,), start, {"plate": True}))
                i += 1
                continue
            if not word.isalnum():
                tokens.append(_Token((word,), start))
                i += 1
                continue
            for length in range(MAX_PHRASE_WORDS, 0, -1):
                chunk = raw[i : i + length]
                if len(chunk) < length or not all(w.isalnum() for w, _ in chunk):
                    continue
                key = tuple(w for w, _ in chunk)
                if key in self.lexicon.phrases:
                    tokens.append(_Token(key, start, dict(self.lexicon.phrases[key])))
                    i += length
                    break
            else:
                tags: dict[str, Any] = {}
                if word.isdigit() and 1 <= int(word) <= 999:
                    tags["count"] = int(word)
                tokens.append(_Token((word,), start, tags))
                i += 1
        return tokens

    # -- detections ------------------------------------------------------------

    def _heads(self, tokens: list[_Token]) -> list[tuple[int, int]]:
        """(first, last) token index of each head group; adjacent heads merge."""
        groups: list[tuple[int, int]] = []
        for i, tok in enumerate(tokens):
            if not tok.is_head:
                continue
            if groups and groups[-1][1] == i - 1:
                groups[-1] = (groups[-1][0], i)
            else:
                groups.append((i, i))
        return groups

    def _premod_start(self, tokens: list[_Token], head_start: int, floor: int) -> int:
        i = head_start - 1
        while i > floor:
            tok = tokens[i]
            if tok.is_boundary:
                break
            if _PREMOD_TAGS & tok.tags.keys():
                i -= 1
            elif tok.text == "of" and i - 1 > floor and "collective" in tokens[i - 1].tags:
                i -= 1
            else:
                break
        return i + 1

    @staticmethod
    def _lead_start(tokens: list[_Token], premod_start: int, floor: int) -> int:
        """Start of action words used as adjectives just before a head's modifiers.

        "beside a parked black sedan", "past parked cars": the action words follow an article or a
        preposition. "a man walking a dog" is left alone: "walking" follows the man, so it's his.
        """
        i = premod_start - 1
        while i > floor and "action" in tokens[i].tags and not tokens[i].is_boundary:
            i -= 1
        if i == premod_start - 1:
            return premod_start  # no action words here
        if i > floor and tokens[i].text in _ADJECTIVE_ACTION_LEADS:
            return i + 1
        return premod_start

    def _detections(
        self, tokens: list[_Token], plates: list[tuple[int, str, bool]]
    ) -> list[Detection]:
        groups = self._heads(tokens)
        if not groups:
            return []
        floors = [-1] + [g[1] for g in groups[:-1]]
        premods = [self._premod_start(tokens, g[0], f) for g, f in zip(groups, floors, strict=True)]
        # An action word right before a head's modifiers describes that head: in "a man beside a
        # parked black sedan" the sedan is parked, not the man (live clip finding: "Person parked").
        lead = [self._lead_start(tokens, p, f) for p, f in zip(premods, floors, strict=True)]
        results: list[tuple[int, Detection]] = []
        negated: list[bool] = []

        for n, (h_start, h_end) in enumerate(groups):
            floor = floors[n]
            sentence_start = floor + 1
            for k in range(h_start - 1, floor, -1):
                if tokens[k].is_sentence_end:
                    sentence_start = k + 1
                    break
            # "no fire or smoke", "no visible smoke or fire": a negation covers the whole
            # "or"/"nor" list, not just its first item (P9 live finding: a false smoke alert).
            between = tokens[floor + 1 : premods[n]]
            carried = (
                n > 0
                and negated[n - 1]
                and bool(between)
                and all(t.text in _NEGATED_LIST_JOINERS for t in between)
            )
            negated.append(carried or self._negated(tokens, h_start, sentence_start))
            if negated[n]:
                continue
            if self._depicted(tokens, h_start, h_end, sentence_start):
                continue

            head_tokens = tokens[h_start : h_end + 1]
            model = next((t.tags["model"] for t in head_tokens if "model" in t.tags), None)
            nouns = [t.tags["object"] for t in head_tokens if "object" in t.tags]
            vague = not model and not nouns
            if model:
                type_ = model[2]
            elif nouns:
                type_ = nouns[-1][0]
            else:
                type_ = "unknown"
            plural = bool(nouns) and nouns[-1][1]

            pre = tokens[premods[n] : h_start]
            colours = [t.tags["colour"] for t in pre if "colour" in t.tags]
            makes = [t.tags["make"] for t in pre if "make" in t.tags]
            # Real numbers win ("a group of 5 people"); the article "a" only counts when nothing
            # else does ("a group of people" -> group default, "people" -> at least 2).
            numbers = [
                t.tags["count"] for t in pre if "count" in t.tags and t.text not in {"a", "an"}
            ]
            collective = next((t.tags["collective"] for t in pre if "collective" in t.tags), None)
            if numbers:
                count = numbers[-1]
            elif collective is not None:
                count = collective
            else:
                count = 2 if plural else 1

            post_end = lead[n + 1] if n + 1 < len(groups) else len(tokens)
            post: list[_Token] = []
            for t in tokens[h_end + 1 : post_end]:
                if t.is_sentence_end:
                    break
                post.append(t)
            clothing: list[str] = []
            for i, t in enumerate(post):
                if "clothing" in t.tags:
                    shade = [
                        p.tags["colour"] for p in post[max(0, i - 2) : i] if "colour" in p.tags
                    ]
                    clothing.append(" ".join([*shade, t.tags["clothing"]]))
            action = next((t.tags["action"] for t in post if "action" in t.tags), None)
            if action is None:
                action = next(
                    (t.tags["action"] for t in tokens[lead[n] : premods[n]] if "action" in t.tags),
                    None,
                )

            uncertain = any("uncertain" in t.tags for t in tokens[sentence_start:h_start])
            if vague:
                confidence = VAGUE_CONFIDENCE
            elif uncertain:
                confidence = UNCERTAIN_CONFIDENCE
            else:
                confidence = DEFAULT_CONFIDENCE

            make = " ".join(makes) if makes else (model[0] if model else None)
            span = tokens[premods[n] : h_end + 1 + len(post)]
            gender = next((t.tags["gender"] for t in head_tokens if "gender" in t.tags), None)
            detection = Detection(
                type=type_,
                colour=" ".join(colours) or None,
                make=make,
                model=model[1] if model else None,
                clothing=tuple(clothing),
                gender=gender if type_ == "person" else None,
                action=action,
                count=max(1, count),
                confidence=confidence,
                text=" ".join(t.text for t in span if not t.is_boundary),
            )
            # One hazard of a kind per frame: "flames ... fire spreading" is one fire.
            if detection.category == "hazard" and any(d.type == detection.type for _, d in results):
                continue
            results.append((tokens[h_start].start, detection))

        return self._attach_plates(results, plates)

    def _negated(self, tokens: list[_Token], h_start: int, sentence_start: int) -> bool:
        window = tokens[max(sentence_start, h_start - 4) : h_start]
        return any("negation" in t.tags for t in window)

    def _depicted(
        self, tokens: list[_Token], h_start: int, h_end: int, sentence_start: int
    ) -> bool:
        before = tokens[max(sentence_start, h_start - 5) : h_start]
        for i, t in enumerate(before):
            if "depiction" in t.tags and any(b.text == "of" for b in before[i + 1 :]):
                return True
        after = [t for t in tokens[h_end + 1 : h_end + 4]]
        if after and after[0].text in {"on", "in"}:
            rest = after[1:]
            if rest and rest[0].text in {"the", "a", "an"}:
                rest = rest[1:]
            if rest and "depiction" in rest[0].tags:
                return True
        return False

    def _attach_plates(
        self, results: list[tuple[int, Detection]], plates: list[tuple[int, str, bool]]
    ) -> list[Detection]:
        detections = [d for _, d in results]
        for pos, value, partial in plates:
            vehicles = [i for i, (_, d) in enumerate(results) if d.category == "vehicle"]
            if not vehicles:
                continue
            before = [i for i in vehicles if results[i][0] <= pos]
            target = before[-1] if before else vehicles[0]
            if detections[target].plate is None:
                detections[target] = detections[target].model_copy(
                    update={"plate": value, "plate_partial": partial}
                )
        return detections

    def _zones(self, tokens: list[_Token]) -> tuple[str, ...]:
        if not self._zone_aliases:
            return ()
        words = [w for t in tokens for w in t.words if w.isalnum()]
        found: list[str] = []
        i = 0
        while i < len(words):
            for length in range(self._zone_max, 0, -1):
                key = tuple(words[i : i + length])
                if len(key) == length and key in self._zone_aliases:
                    zone = self._zone_aliases[key]
                    if zone not in found:
                        found.append(zone)
                    i += length
                    break
            else:
                i += 1
        return tuple(found)
