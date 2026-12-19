from agent.llm.base import LLMOutputError, LLMProvider, LLMResult, LLMUnavailable, Message
from agent.llm.ollama import OllamaProvider


def make_provider(settings) -> LLMProvider:
    """Pick the provider from settings. Only Ollama today; add others here."""
    return OllamaProvider(
        settings.ollama_url,
        settings.model,
        num_ctx=settings.num_ctx,
        timeout_s=settings.llm_timeout_s,
    )


__all__ = [
    "LLMOutputError",
    "LLMProvider",
    "LLMResult",
    "LLMUnavailable",
    "Message",
    "OllamaProvider",
    "make_provider",
]
