"""Provider interface: the rest of the agent never knows which model it talks to.

A provider takes chat messages plus a Pydantic model describing the expected
output, and returns a validated instance of that model (or raises). Swapping
Llama for another local model or a hosted API means writing one more class.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, Literal, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


@dataclass
class Message:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass
class LLMResult(Generic[T]):  # noqa: UP046 (3.11 has no PEP 695 syntax)
    parsed: T
    raw: str
    prompt_tokens: int
    completion_tokens: int
    seconds: float


class LLMOutputError(ValueError):
    """The model answered, but not with valid output for the schema."""

    def __init__(self, message: str, raw: str, prompt_tokens: int = 0, completion_tokens: int = 0):
        super().__init__(message)
        self.raw = raw
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens


class LLMUnavailable(RuntimeError):
    """The model could not be reached at all (server down, timeout)."""


class LLMProvider(Protocol):
    name: str

    def complete(self, messages: list[Message], schema: type[T]) -> LLMResult[T]: ...
