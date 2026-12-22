"""Did the action work? Check, don't assume.

Recovered means, for `verify_passes` checks in a row: no alert firing, the
end-to-end smoke check passes, and every container of the touched service is
running and healthy. If that does not happen within `verify_timeout_s`, the
caller decides what is next: one more try with a different fix, then a human.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from agent.detect import firing_alerts
from agent.tools import parse_call
from agent.tools.base import ToolContext


@dataclass
class VerifyResult:
    recovered: bool
    seconds: float
    checks: int
    last: dict = field(default_factory=dict)  # what the last check saw

    def line(self) -> str:
        if self.recovered:
            return f"recovered: verified after {self.seconds:.0f}s ({self.checks} checks)"
        alerts = ", ".join(self.last.get("alerts", [])) or "none"
        return (
            f"NOT recovered after {self.seconds:.0f}s: alerts firing: {alerts}; "
            f"smoke check {'pass' if self.last.get('smoke') else 'fail'}; "
            f"service healthy: {self.last.get('service_ok')}"
        )


class Verifier:
    def __init__(self, ctx: ToolContext, sleep=time.sleep, clock=time.monotonic):
        self.ctx = ctx
        self.sleep = sleep
        self.clock = clock

    def check(self, service: str | None) -> dict:
        try:
            alerts = [f"{a.name}/{a.service}" for a in firing_alerts(self.ctx.prom)]
        except Exception as exc:  # Prometheus down: we cannot call it recovered
            alerts = [f"prometheus unreachable ({type(exc).__name__})"]
        tool, args = parse_call("run_smoke_check", {})
        smoke = bool(tool(args, self.ctx).data.get("passed"))
        service_ok = True
        if service:
            statuses = self.ctx.docker.status(service)
            service_ok = bool(statuses) and all(
                s.state == "running" and s.health in (None, "healthy") for s in statuses
            )
        return {"alerts": alerts, "smoke": smoke, "service_ok": service_ok}

    def verify(self, service: str | None) -> VerifyResult:
        s = self.ctx.settings
        t0 = self.clock()
        passes = checks = 0
        last: dict = {}
        while True:
            last = self.check(service)
            checks += 1
            ok = not last["alerts"] and last["smoke"] and last["service_ok"]
            passes = passes + 1 if ok else 0
            elapsed = self.clock() - t0
            if passes >= s.verify_passes:
                return VerifyResult(True, elapsed, checks, last)
            if elapsed >= s.verify_timeout_s:
                return VerifyResult(False, elapsed, checks, last)
            self.sleep(s.verify_poll_s)
