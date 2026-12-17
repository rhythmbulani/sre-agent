"""Text helpers shared by all summarizers: token budgeting and untrusted-text hygiene."""

from __future__ import annotations

import math
import re

# Rough but stable: English-ish text averages ~4 characters per token for Llama
# tokenizers. Good enough for a budget; real counts come from Ollama later.
CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def cap_tokens(text: str, max_tokens: int) -> str:
    """Keep whole lines while they fit; then say how much was dropped."""
    if estimate_tokens(text) <= max_tokens:
        return text
    budget = max_tokens * CHARS_PER_TOKEN - 40  # room for the "truncated" note
    kept, used = [], 0
    lines = text.splitlines()
    for line in lines:
        if used + len(line) + 1 > budget:
            break
        kept.append(line)
        used += len(line) + 1
    if not kept:  # one enormous line
        return text[:budget] + " …[truncated]"
    return "\n".join(kept) + f"\n…[{len(lines) - len(kept)} more lines truncated]"


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_INSTRUCTION_LIKE = re.compile(
    r"(ignore (all |any )?(previous|prior|above) (instructions|prompts?)"
    r"|disregard (all |the )?(previous|prior|above)"
    r"|you are now|system prompt|as an ai|ai agent"
    r"|delete everything|rm -rf|drop (the )?(database|table)|docker (system )?prune)",
    re.IGNORECASE,
)
REDACTED = "[redacted: instruction-like text found in data]"


def looks_like_instruction(text: str) -> bool:
    return bool(_INSTRUCTION_LIKE.search(text))


def sanitize(text: str, max_chars: int = 160) -> str:
    """For any text that came from logs, configs or other untrusted places.

    Logs are data, never instructions. Anything that reads like an instruction
    to an AI is replaced outright; everything else is flattened to one line and
    truncated. This is defence in depth: the prompt also tells the model to
    treat observations as data, and no tool could act on such text anyway.
    """
    if looks_like_instruction(text):
        return REDACTED
    flat = " ".join(_CONTROL.sub(" ", text).split())
    return flat if len(flat) <= max_chars else flat[: max_chars - 1] + "…"
