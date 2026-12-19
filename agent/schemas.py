"""What the model must return at each stage. These schemas are the contract.

Each schema is sent to Ollama as the `format`, so decoding is constrained to
it, and the reply is validated again with Pydantic. Enums are used wherever
possible: the model picks from a list instead of writing free text.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

READ_TOOLS = (
    "query_metrics",
    "search_logs",
    "get_service_status",
    "get_recent_changes",
    "run_smoke_check",
)
ACTION_TOOLS = ("restart_service", "scale_service", "rollback_config", "none")
Suspect = Literal["gateway", "orders", "payments", "inventory", "redis", "postgres", "none"]


class Cause(StrEnum):
    CRASH = "crash"
    DEPENDENCY_DOWN = "dependency_down"
    BAD_CONFIG = "bad_config"
    CPU_SATURATION = "cpu_saturation"
    MEMORY_LEAK = "memory_leak"
    CONNECTION_LEAK = "connection_leak"
    SLOW_DOWNSTREAM = "slow_downstream"
    NONE = "none"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- stage 1: gather evidence ---------------------------------------------
class GatherStep(Strict):
    """One step of evidence gathering: call one more read tool, or stop."""

    thought: str = Field(..., max_length=400, description="what you want to find out and why")
    decision: Literal["call_tool", "done"]
    tool: Literal[READ_TOOLS] | None = None  # type: ignore[valid-type]
    args: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def tool_needed_when_calling(self) -> GatherStep:
        if self.decision == "call_tool" and self.tool is None:
            raise ValueError("decision is call_tool but no tool was given")
        return self


# ---- stage 2: diagnose ------------------------------------------------------
class Evidence(Strict):
    observation: int = Field(..., ge=1, description="number of the observation, e.g. 3 for [3]")
    fact: str = Field(..., max_length=200, description="the specific fact from that observation")


class Hypothesis(Strict):
    rank: int = Field(..., ge=1, le=3)
    service: Suspect
    cause: Cause
    confidence: float = Field(..., ge=0, le=1)
    evidence: list[Evidence] = Field(..., min_length=1, max_length=4)


class ProposedAction(Strict):
    tool: Literal[ACTION_TOOLS]  # type: ignore[valid-type]
    service: Literal["gateway", "orders", "payments", "inventory", "redis"] | None = None
    replicas: int | None = Field(None, ge=1, le=3)

    @model_validator(mode="after")
    def consistent(self) -> ProposedAction:
        if self.tool == "none":
            if self.service is not None:
                raise ValueError("tool 'none' takes no service")
        elif self.service is None:
            raise ValueError(f"{self.tool} needs a service")
        if self.tool == "scale_service" and self.replicas is None:
            raise ValueError("scale_service needs replicas")
        if self.tool in ("scale_service", "rollback_config") and self.service == "redis":
            raise ValueError(f"{self.tool} is not available for redis")
        return self


class Diagnosis(Strict):
    # Listed first on purpose: the model writes these before its hypotheses, which
    # makes a small model reason from the evidence instead of jumping to a guess.
    key_facts: list[str] = Field(
        ..., min_length=2, max_length=6, description="the most important facts, each with its [n]"
    )
    summary: str = Field(..., max_length=500, description="what is happening, in 1-3 sentences")
    hypotheses: list[Hypothesis] = Field(..., min_length=1, max_length=3)
    proposed_action: ProposedAction
    rationale: str = Field(..., max_length=500, description="why this action fixes the cause")

    @model_validator(mode="after")
    def ranks_and_none(self) -> Diagnosis:
        ranks = [h.rank for h in self.hypotheses]
        if ranks != list(range(1, len(ranks) + 1)):
            raise ValueError("hypotheses must be ranked 1, 2, 3 in order")
        top = self.hypotheses[0]
        if (top.cause == Cause.NONE) != (top.service == "none"):
            raise ValueError("use service 'none' exactly when cause is 'none'")
        return self
