"""Versioned runtime prompts (architecture §7.6, task 4.1; prompt-log Part B).

Layout rule: stable text first (instructions, property context), volatile text last (the trigger,
the frame, the question), so providers that cache prompt prefixes can reuse them.
Untrusted text (frame descriptions, captions, questions) only ever appears inside a data block.
"""

import re

from app.llm.prompts import decision_agent, extraction, qa, summarization

_TAG = re.compile(r"</?\s*data\b[^>]*>", re.IGNORECASE)


def data_block(kind: str, text: str) -> str:
    """Wrap untrusted text so it can't close the block early or pose as a new one."""
    return f'<data kind="{kind}">\n{_TAG.sub("[tag removed]", text)}\n</data>'


PROMPT_VERSIONS: dict[str, str] = {
    "decision": decision_agent.VERSION,
    "extraction": extraction.VERSION,
    "summary": summarization.VERSION,
    "video_summary": summarization.VIDEO_VERSION,
    "qa": qa.VERSION,
}
