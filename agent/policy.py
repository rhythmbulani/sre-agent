"""The policy engine: deterministic rules that decide whether a write action may run.

No LLM is involved here. The model can only propose; this code decides, and a
proposal that passes still needs a human for medium and high risk. Checks, in
order (the first failing one wins):

    kill switch -> allowlist -> scope -> replica limits -> cooldown -> one at a time
    -> risk tier (low: automatic; medium/high: human approval)

The kill switch and the lock are checked again immediately before execution
(`Policy.executing`), so a kill switch set while waiting for approval still stops
the action.
"""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from agent.infra.docker_gateway import ACTIONABLE_SERVICES, APP_SERVICES, MAX_REPLICAS
from agent.settings import Settings
from agent.tools.base import Risk, Tool, ToolInput
from common.fsutil import atomic_write_text

# The only write actions that exist, and the services each may touch.
ALLOWED: dict[str, tuple[str, ...]] = {
    "restart_service": ACTIONABLE_SERVICES,  # apps + redis
    "scale_service": APP_SERVICES,
    "rollback_config": APP_SERVICES,
}


class PolicyDenied(PermissionError):
    pass


@dataclass
class Decision:
    allowed: bool
    needs_approval: bool
    risk: str
    reason: str
    rule: str  # which rule decided: kill_switch, allowlist, scope, ..., tier


class Policy:
    def __init__(self, settings: Settings, clock=time.time):
        self.s = settings
        self.clock = clock
        self.state_dir = Path(settings.runs_dir) / "policy"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.cooldown_file = self.state_dir / "cooldowns.json"
        self.lock_file = self.state_dir / "action.lock"

    # ---- individual rules ----------------------------------------------
    def kill_reason(self) -> str | None:
        if self.s.kill or os.environ.get("SRE_AGENT_KILL", "").strip() in ("1", "true", "yes"):
            return "kill switch is on (SRE_AGENT_KILL)"
        if Path(self.s.kill_file).exists():
            return f"kill switch is on ({Path(self.s.kill_file).name} file exists)"
        return None

    def _cooldowns(self) -> dict[str, float]:
        if not self.cooldown_file.exists():
            return {}
        return json.loads(self.cooldown_file.read_text(encoding="utf-8"))

    def cooldown_left(self, service: str) -> float:
        last = self._cooldowns().get(service)
        return 0.0 if last is None else max(0.0, last + self.s.cooldown_s - self.clock())

    def record_action(self, service: str) -> None:
        data = self._cooldowns()
        data[service] = self.clock()
        atomic_write_text(self.cooldown_file, json.dumps(data))

    def lock_held(self) -> bool:
        if not self.lock_file.exists():
            return False
        age = self.clock() - self.lock_file.stat().st_mtime
        if age > self.s.lock_stale_s:  # left behind by a crashed run
            self.lock_file.unlink(missing_ok=True)
            return False
        return True

    # ---- the decision ---------------------------------------------------
    def check(self, tool: Tool, args: ToolInput, touched: frozenset[str] = frozenset()) -> Decision:
        """`touched`: services this same incident already acted on. The cooldown stops
        incidents from acting on a service over and over; it does not block the one
        second try inside an incident, which `max_fixes` limits instead."""
        risk = tool.risk.value

        def deny(rule: str, reason: str) -> Decision:
            return Decision(False, False, risk, reason, rule)

        if reason := self.kill_reason():
            return deny("kill_switch", reason)
        if tool.name not in ALLOWED:
            return deny("allowlist", f"{tool.name} is not an allowlisted action")
        service = getattr(args, "service", None)
        if service not in ALLOWED[tool.name]:
            return deny("scope", f"{tool.name} may not touch {service!r}")
        if tool.name == "scale_service" and not 1 <= args.replicas <= MAX_REPLICAS:
            return deny("replicas", f"replicas must be 1..{MAX_REPLICAS}, got {args.replicas}")
        if service not in touched and (left := self.cooldown_left(service)) > 0:
            return deny("cooldown", f"{service} was changed recently; cooldown {left:.0f}s left")
        if self.lock_held():
            return deny("one_at_a_time", "another action is in progress")
        if tool.risk is Risk.LOW:
            return Decision(True, False, risk, "low risk: runs automatically", "tier")
        return Decision(True, True, risk, f"{risk} risk: needs human approval", "tier")

    @contextmanager
    def executing(self, service: str):
        """Hold the global action lock while one action runs; re-check the kill switch.

        The cooldown starts even if the action fails: the service was touched."""
        if reason := self.kill_reason():
            raise PolicyDenied(reason)
        self.lock_held()  # clears a stale lock
        try:
            fd = os.open(self.lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            raise PolicyDenied("another action is in progress") from exc
        os.write(fd, f"{os.getpid()} {service}".encode())
        os.close(fd)
        try:
            yield
        finally:
            self.record_action(service)
            self.lock_file.unlink(missing_ok=True)
