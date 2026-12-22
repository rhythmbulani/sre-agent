"""What every tool has in common.

A tool = a Pydantic input model + a risk tier + a run() that returns a ToolOutput.
  * The input model is the contract with the LLM: its JSON schema is what the
    model sees, and anything that doesn't validate never runs.
  * ToolOutput.summary is the ONLY thing the model sees, always token-capped.
    ToolOutput.data keeps structured details for the audit log and verifier.
"""

from __future__ import annotations

import math
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, ClassVar, Literal

import httpx
from pydantic import BaseModel, ConfigDict

from agent.infra.docker_gateway import DockerGateway
from agent.infra.prometheus import PrometheusClient
from agent.settings import Settings
from agent.summarize.text import cap_tokens, sanitize
from common.config import ConfigStore

AppService = Literal["gateway", "orders", "payments", "inventory"]
Target = Literal["gateway", "orders", "payments", "inventory", "redis"]
ReadTarget = Literal["gateway", "orders", "payments", "inventory", "redis", "postgres"]


class Risk(StrEnum):
    READ = "read"  # observes only: runs automatically
    LOW = "low"  # restart: automatic, with a cooldown
    MEDIUM = "medium"  # scale: needs human approval
    HIGH = "high"  # config rollback: needs human approval


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")  # unknown fields are an error, not ignored


class ToolOutput(BaseModel):
    ok: bool
    summary: str
    data: dict[str, Any] = {}


@dataclass
class ToolContext:
    settings: Settings
    prom: PrometheusClient
    docker: DockerGateway
    config: ConfigStore
    http: httpx.Client
    # Set during an investigation: logs and metrics older than this belong to an
    # earlier, unrelated period and are left out (they confused the model).
    not_before: float | None = None
    # Set after a demo reset: nothing before this moment belongs to the incident, not
    # even as a baseline. Without it, back-to-back runs show the model the last one.
    clean_since: float | None = None

    def clamp_minutes(self, minutes: int, minimum: int = 1) -> int:
        if self.not_before is None:
            return minutes
        available = math.ceil((time.time() - self.not_before) / 60)
        return max(minimum, min(minutes, available))

    def since_s(self, minutes: int) -> int:
        """A look-back window for Docker, which only takes whole seconds. Rounded up: seeing
        a second too much is harmless, missing the deploy that caused the incident is not."""
        if self.clean_since is None:
            return minutes * 60
        return min(minutes * 60, math.ceil(time.time() - self.clean_since) + 1)

    @classmethod
    def from_settings(cls, settings: Settings) -> ToolContext:
        return cls(
            settings=settings,
            prom=PrometheusClient(settings.prometheus_url, settings.http_timeout_s),
            docker=DockerGateway(settings.compose_project, settings.prom_targets_dir),
            config=ConfigStore(settings.config_root),
            http=httpx.Client(timeout=settings.http_timeout_s),
        )


class Tool(ABC):
    name: ClassVar[str]
    description: ClassVar[str]
    risk: ClassVar[Risk]
    Input: ClassVar[type[ToolInput]]

    def __call__(self, args: ToolInput, ctx: ToolContext) -> ToolOutput:
        try:
            out = self.run(args, ctx)
        except Exception as exc:  # a broken dependency must not crash the agent loop
            out = ToolOutput(
                ok=False,
                summary=f"{self.name} failed: {type(exc).__name__}: {sanitize(str(exc), 200)}",
            )
        out.summary = cap_tokens(out.summary, ctx.settings.max_tool_tokens)
        return out

    @abstractmethod
    def run(self, args: ToolInput, ctx: ToolContext) -> ToolOutput: ...
