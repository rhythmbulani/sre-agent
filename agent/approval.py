"""Human approval for medium- and high-risk actions.

The CLI approver shows what the agent wants to do and why, and waits for a
typed "yes". Anything else, including an empty line, no terminal or an error,
counts as a rejection. Defaults always fail safe.

PendingApprover is the same idea for the web UI: the agent's thread blocks in
approve() until someone answers that exact request, or time runs out (= rejected).
"""

from __future__ import annotations

import sys
import threading
import time
import uuid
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


class PendingApprover:
    """Holds one request open until another thread (the web UI) answers it."""

    def __init__(self, timeout_s: float = 600.0):
        self.timeout_s = timeout_s
        self._lock = threading.Lock()
        self._answered = threading.Event()
        self._id: str | None = None
        self._req: ApprovalRequest | None = None
        self._deadline = 0.0
        self._decision: ApprovalDecision | None = None

    def pending(self) -> dict | None:
        with self._lock:
            if self._req is None:
                return None
            left = max(0, round(self._deadline - time.monotonic()))
            return {"id": self._id, "seconds_left": left, **self._req.__dict__}

    def decide(self, request_id: str, approved: bool) -> bool:
        """Answer the open request. False if it is not the one being asked about, so a
        late or repeated click can never approve a different action."""
        with self._lock:
            if self._req is None or self._decision is not None or request_id != self._id:
                return False
            self._decision = ApprovalDecision(approved, "human", "in the web UI")
            self._answered.set()
            return True

    def approve(self, req: ApprovalRequest) -> ApprovalDecision:
        with self._lock:
            self._answered.clear()
            self._decision = None
            self._id, self._req = uuid.uuid4().hex, req
            self._deadline = time.monotonic() + self.timeout_s
        self._answered.wait(self.timeout_s)
        with self._lock:
            self._id = self._req = None
            return self._decision or ApprovalDecision(
                False, "no human available", f"no answer within {self.timeout_s:.0f}s"
            )


class AutoApprover:
    """Approves everything. Only for the evaluation (--approve-all) and tests; the
    audit log records that no human looked."""

    def approve(self, req: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(True, "auto-approve flag")


class DenyAll:
    def approve(self, req: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(False, "deny-all", "approvals disabled")
