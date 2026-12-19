"""Ollama provider (local open-source models such as Llama 3.1 8B).

Small models are unreliable, so every call is made as deterministic and as
constrained as Ollama allows:
  * temperature 0 and a fixed seed
  * `format` = the Pydantic model's JSON schema, so decoding is grammar-constrained
  * num_ctx set explicitly (Ollama's default context is small and silently truncates)
The reply is still validated with Pydantic, because constrained decoding guarantees
shape, not meaning (e.g. min/max lengths, cross-field rules).
"""

from __future__ import annotations

import time

import httpx
from pydantic import ValidationError

from agent.llm.base import LLMOutputError, LLMResult, LLMUnavailable, Message, T


class OllamaProvider:
    def __init__(
        self,
        base_url: str,
        model: str,
        num_ctx: int = 8192,
        timeout_s: float = 300.0,
        http: httpx.Client | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.name = f"ollama:{model}"
        self.num_ctx = num_ctx
        self.http = http or httpx.Client(timeout=timeout_s)

    def complete(self, messages: list[Message], schema: type[T]) -> LLMResult[T]:
        body = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "format": schema.model_json_schema(),
            "stream": False,
            "options": {"temperature": 0, "seed": 42, "num_ctx": self.num_ctx},
        }
        start = time.perf_counter()
        try:
            resp = self.http.post(f"{self.base_url}/api/chat", json=body)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise LLMUnavailable(f"ollama call failed: {type(exc).__name__}: {exc}") from exc
        seconds = time.perf_counter() - start
        data = resp.json()
        raw = data.get("message", {}).get("content", "")
        prompt_tokens = int(data.get("prompt_eval_count", 0))
        completion_tokens = int(data.get("eval_count", 0))
        try:
            parsed = schema.model_validate_json(raw)
        except ValidationError as exc:
            raise LLMOutputError(short_errors(exc), raw, prompt_tokens, completion_tokens) from exc
        return LLMResult(parsed, raw, prompt_tokens, completion_tokens, seconds)


def short_errors(exc: ValidationError) -> str:
    """Compact validation errors, fit to show the model on a retry."""
    parts = []
    for err in exc.errors()[:5]:
        loc = ".".join(str(x) for x in err["loc"]) or "(root)"
        parts.append(f"{loc}: {err['msg']}")
    return "; ".join(parts)
