"""Tool registry: the complete list of things the agent can do. Nothing else exists."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from agent.tools.base import Risk, Tool, ToolContext, ToolInput, ToolOutput
from agent.tools.read import (
    GetRecentChanges,
    GetServiceStatus,
    QueryMetrics,
    RunSmokeCheck,
    SearchLogs,
)
from agent.tools.write import RestartService, RollbackConfig, ScaleService, WriteIncidentReport

TOOLS: dict[str, Tool] = {
    t.name: t
    for t in [
        QueryMetrics(),
        SearchLogs(),
        GetServiceStatus(),
        GetRecentChanges(),
        RunSmokeCheck(),
        RestartService(),
        ScaleService(),
        RollbackConfig(),
        WriteIncidentReport(),
    ]
}


class UnknownTool(KeyError):
    pass


def parse_call(name: str, args: dict[str, Any]) -> tuple[Tool, ToolInput]:
    """Validate a proposed call. Raises UnknownTool or pydantic.ValidationError."""
    tool = TOOLS.get(name)
    if tool is None:
        raise UnknownTool(name)
    return tool, tool.Input.model_validate(args)


def schemas(risks: set[Risk] | None = None) -> dict[str, dict]:
    """JSON schema per tool, optionally only for some risk tiers (used to build prompts)."""
    return {
        name: {
            "description": t.description,
            "risk": t.risk.value,
            "input": t.Input.model_json_schema(),
        }
        for name, t in TOOLS.items()
        if risks is None or t.risk in risks
    }


__all__ = [
    "TOOLS",
    "Risk",
    "Tool",
    "ToolContext",
    "ToolInput",
    "ToolOutput",
    "UnknownTool",
    "ValidationError",
    "parse_call",
    "schemas",
]
