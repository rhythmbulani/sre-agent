"""Tools that change the system. Each has a risk tier; the policy engine (phase 4)
decides whether a call may run. These classes only do the change and report back."""

from __future__ import annotations

import time
from datetime import UTC, datetime

from pydantic import Field

from agent.infra.docker_gateway import MAX_REPLICAS
from agent.tools.base import AppService, Risk, Target, Tool, ToolContext, ToolInput, ToolOutput


class RestartService(Tool):
    name = "restart_service"
    description = (
        "Restart every container of a service. Clears in-memory problems (crash, "
        "leaks, stuck threads). Does NOT fix bad config: it re-reads the same config. "
        "Does NOT add capacity."
    )
    risk = Risk.LOW

    class Input(ToolInput):
        service: Target
        reason: str = Field(..., min_length=5, max_length=200)

    def run(self, args: Input, ctx: ToolContext, wait_s: float = 40.0) -> ToolOutput:
        ctx.docker.restart(args.service)
        deadline = time.monotonic() + wait_s
        statuses = ctx.docker.status(args.service)
        while time.monotonic() < deadline:
            statuses = ctx.docker.status(args.service)
            if all(s.state == "running" and s.health in (None, "healthy") for s in statuses):
                break
            time.sleep(1)
        state = ", ".join(
            f"{s.name} {s.state}{'/' + s.health if s.health else ''}" for s in statuses
        )
        healthy = all(s.state == "running" and s.health in (None, "healthy") for s in statuses)
        return ToolOutput(
            ok=healthy, summary=f"restarted {args.service}: {state}", data={"healthy": healthy}
        )


class ScaleService(Tool):
    name = "scale_service"
    description = (
        f"Set how many copies of a service run (1 to {MAX_REPLICAS}). Helps when one "
        "copy is overloaded (CPU saturated, or all workers busy)."
    )
    risk = Risk.MEDIUM

    class Input(ToolInput):
        service: AppService
        replicas: int = Field(..., ge=1, le=MAX_REPLICAS)
        reason: str = Field(..., min_length=5, max_length=200)

    def run(self, args: Input, ctx: ToolContext) -> ToolOutput:
        count = ctx.docker.scale(args.service, args.replicas)
        return ToolOutput(
            ok=True, summary=f"{args.service} now has {count} replica(s)", data={"replicas": count}
        )


class RollbackConfig(Tool):
    name = "rollback_config"
    description = (
        "Restore a service's previous config version (undo the last deploy). The "
        "service picks it up within ~1s, no restart needed."
    )
    risk = Risk.HIGH

    class Input(ToolInput):
        service: AppService
        reason: str = Field(..., min_length=5, max_length=200)

    def run(self, args: Input, ctx: ToolContext) -> ToolOutput:
        try:
            change = ctx.config.rollback(args.service, reason=args.reason, author="sre-agent")
        except LookupError:
            return ToolOutput(
                ok=False,
                summary=f"{args.service}: no previous config to roll "
                "back to (nothing was deployed)",
            )
        diff = "; ".join(f"{k} {v['from']!r}->{v['to']!r}" for k, v in change["diff"].items())
        return ToolOutput(
            ok=True, summary=f"rolled back {args.service} config: {diff}", data={"change": change}
        )


class WriteIncidentReport(Tool):
    name = "write_incident_report"
    description = "Write the final incident report (markdown) for humans."
    # Tiered as read: it only ever writes a new file under runs/incidents/.
    risk = Risk.READ

    class Input(ToolInput):
        incident_id: str = Field(..., pattern=r"^[A-Za-z0-9_-]{1,40}$")  # no path tricks
        title: str = Field(..., max_length=120)
        summary: str = Field(..., max_length=1500)
        root_cause: str = Field(..., max_length=800)
        evidence: list[str] = Field(default_factory=list, max_length=12)
        actions_taken: list[str] = Field(default_factory=list, max_length=8)
        outcome: str = Field(..., max_length=500)
        follow_ups: list[str] = Field(default_factory=list, max_length=8)

    def run(self, args: Input, ctx: ToolContext) -> ToolOutput:
        folder = ctx.settings.runs_dir / "incidents" / args.incident_id
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "report.md"

        def bullets(items: list[str]) -> str:
            return "\n".join("- " + " ".join(i.split()) for i in items) or "- none"

        path.write_text(
            f"# {args.title}\n\n"
            f"_Incident {args.incident_id}, written "
            f"{datetime.now(UTC).isoformat(timespec='seconds')} by the SRE agent_\n\n"
            f"## Summary\n{args.summary}\n\n"
            f"## Root cause\n{args.root_cause}\n\n"
            f"## Evidence\n{bullets(args.evidence)}\n\n"
            f"## Actions taken\n{bullets(args.actions_taken)}\n\n"
            f"## Outcome\n{args.outcome}\n\n"
            f"## Follow-ups\n{bullets(args.follow_ups)}\n",
            encoding="utf-8",
        )
        return ToolOutput(
            ok=True, summary=f"report written to {path.name}", data={"path": str(path)}
        )
