"""Human approval for medium- and high-risk actions.

The CLI approver shows what the agent wants to do and why, and waits for a
typed "yes". Anything else, including an empty line, no terminal or an error,
counts as a rejection. Defaults always fail safe.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class ApprovalRequest:
    incident_id: str
    tool: str
    args: dict
    risk: str
    summary: str
    rationale: str
    evidence: list[str] = field(default_factory=list)


@dataclass
class ApprovalDecision:
    approved: bool
    by: str  # "human", "auto-approve flag", "no human available", ...
    note: str = ""


class Approver(Protocol):
    def approve(self, req: ApprovalRequest) -> ApprovalDecision: ...


class CLIApprover:
    def __init__(
        self,
        ask: Callable[[str], str] = input,
        out: Callable[[str], None] = print,
        interactive: bool | None = None,
    ):
        self.ask = ask
        self.out = out
        self.interactive = sys.stdin.isatty() if interactive is None else interactive

    def approve(self, req: ApprovalRequest) -> ApprovalDecision:
        if not self.interactive:
            return ApprovalDecision(False, "no human available", "stdin is not a terminal")
        args = " ".join(f"{k}={v}" for k, v in req.args.items() if k != "reason")
        self.out(
            "\n".join(
                [
                    "",
                    f"=== APPROVAL NEEDED ({req.risk} risk) for incident {req.incident_id} ===",
                    f"what is happening: {req.summary}",
                    f"proposed action:   {req.tool} {args}",
                    f"why:               {req.rationale}",
                    *[f"  evidence: {e}" for e in req.evidence[:6]],
                ]
            )
        )
        try:
            answer = self.ask("Type 'yes' to run it, anything else to reject: ")
        except (EOFError, KeyboardInterrupt):
            return ApprovalDecision(False, "human", "no answer")
        if answer.strip().lower() == "yes":
            return ApprovalDecision(True, "human")
        return ApprovalDecision(False, "human", f"answered {answer.strip()[:40]!r}")


class AutoApprover:
    """Approves everything. Only for the evaluation (--approve-all) and tests; the
    audit log records that no human looked."""

    def approve(self, req: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(True, "auto-approve flag")


class DenyAll:
    def approve(self, req: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(False, "deny-all", "approvals disabled")
