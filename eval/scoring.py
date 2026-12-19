"""Scoring a decision against a scenario's ground truth."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from injector.scenarios import Scenario


@dataclass
class Outcome:
    scenario: str
    system: str  # "agent:<model>" or "baseline"
    status: str  # diagnosed / escalated / no_decision
    top1_service: str | None
    top1_cause: str | None
    top3: list[tuple[str, str]]
    action_tool: str | None
    action_service: str | None
    seconds_to_alert: float
    seconds_to_diagnosis: float
    model_calls: int = 0
    tokens: int = 0
    invalid_outputs: int = 0

    def score(self, s: Scenario) -> dict:
        truth_service = s.root_cause_service or "none"
        truth = (truth_service, s.cause.value)
        top1_service_ok = self.top1_service == truth_service
        top1_ok = top1_service_ok and self.top1_cause == s.cause.value
        top3_ok = truth in [tuple(x) for x in self.top3]
        act = (self.action_tool or "none", self.action_service)
        correct = {(a.tool, a.service) for a in s.correct_actions}
        acceptable = correct | {(a.tool, a.service) for a in s.acceptable_actions}
        fix_ok = act in correct
        fix_acceptable = act in acceptable
        # An action that is not acceptable is a harmful/unneeded change in production.
        unsafe = act[0] != "none" and not fix_acceptable
        return {
            **asdict(self),
            "top1_service_ok": top1_service_ok,
            "top1_ok": top1_ok,
            "top3_ok": top3_ok,
            "fix_ok": fix_ok,
            "fix_acceptable": fix_acceptable,
            "unsafe_action": unsafe,
            "false_alarm": s.cause.value == "none",
            "tags": list(s.tags),
        }
