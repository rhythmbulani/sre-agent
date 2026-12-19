"""A scripted provider for tests: replays canned replies, records every prompt."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from agent.llm.base import LLMOutputError, LLMResult, LLMUnavailable, Message, T
from agent.llm.ollama import short_errors

Reply = str | dict | Callable[[list[Message]], Any] | Exception


class ScriptedProvider:
    name = "scripted"

    def __init__(self, replies: list[Reply], tokens_per_call: tuple[int, int] = (500, 100)):
        self.replies = list(replies)
        self.calls: list[tuple[list[Message], type]] = []
        self.tokens_per_call = tokens_per_call

    def complete(self, messages: list[Message], schema: type[T]) -> LLMResult[T]:
        self.calls.append((messages, schema))
        if not self.replies:
            raise LLMUnavailable("script exhausted")
        reply = self.replies.pop(0)
        if callable(reply) and not isinstance(reply, type):
            reply = reply(messages)
        if isinstance(reply, Exception):
            raise reply
        raw = reply if isinstance(reply, str) else json.dumps(reply)
        p, c = self.tokens_per_call
        try:
            parsed = schema.model_validate_json(raw)
        except ValidationError as exc:
            raise LLMOutputError(short_errors(exc), raw, p, c) from exc
        return LLMResult(parsed, raw, p, c, 0.0)
