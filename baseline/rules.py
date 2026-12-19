"""Rule-based baseline: what a simple runbook script would do.

It looks only at the firing alerts and maps the most severe one to a fixed
action on the alerting service. No logs, no change history, no reasoning.
This is a fair, honest opponent: it is exactly how many teams automate today.
"""

from __future__ import annotations

from dataclasses import dataclass

from agent.detect import Alert

# Most severe first. (cause guess, action) per alert name.
RULES: list[tuple[str, str, str]] = [
    ("ServiceDown", "crash", "restart_service"),
    ("DependencyDown", "dependency_down", "restart_service"),  # acts on the dependency
    ("HighErrorRate", "crash", "restart_service"),
    ("HighCPU", "cpu_saturation", "scale_service"),
    ("HighMemory", "memory_leak", "restart_service"),
    ("HighLatencyP95", "slow_downstream", "restart_service"),
    ("ErrorLogSpike", "crash", "restart_service"),
]
ACTIONABLE = {"gateway", "orders", "payments", "inventory", "redis"}


@dataclass
class BaselineDecision:
    service: str
    cause: str
    tool: str
    replicas: int | None
    rule: str


def decide(alerts: list[Alert]) -> BaselineDecision | None:
    for name, cause, tool in RULES:
        for a in alerts:
            if a.name != name:
                continue
            target = a.dependency if name == "DependencyDown" and a.dependency else a.service
            if target not in ACTIONABLE:
                continue
            replicas = 2 if tool == "scale_service" else None
            return BaselineDecision(target, cause, tool, replicas, f"{name} on {a.service}")
    return None
