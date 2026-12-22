"""Phase 4: investigate, then act safely, verify, and report.

    investigate (read-only, see loop.py)
      -> proposed action "none"       -> report, no change made
      -> policy check  -- denied      -> escalate
      -> approval (medium/high risk)  -- rejected -> escalate
      -> execute (under the action lock, kill switch re-checked)
      -> verify recovery               -- not recovered -> one more try with a different
                                          fix, through all the same checks, then escalate
      -> closing summary (optional) and report

The model's output never reaches Docker directly: the proposed action is a
validated enum-only object, turned into a typed tool call here, checked by the
deterministic policy, and only then run.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from pydantic import ValidationError

from agent.approval import ApprovalDecision, ApprovalRequest, Approver
from agent.detect import Incident
from agent.llm.base import LLMProvider
from agent.loop import Escalation, InvestigationResult, Investigator
from agent.policy import Decision, Policy, PolicyDenied
from agent.schemas import Diagnosis, ProposedAction
from agent.summary import IncidentSummary, summarize
from agent.tools import parse_call
from agent.tools.base import ToolContext
from agent.verify import Verifier, VerifyResult


@dataclass
class Attempt:
    """A fix that ran and did not work, before the second try."""

    action: dict
    approval: ApprovalDecision | None
    action_output: str | None
    verify: VerifyResult


@dataclass
class ResponseResult:
    investigation: InvestigationResult
    # recovered / no_action / escalated / not_recovered
    status: str
    action: dict | None = None  # tool + args that were (or would have been) run
    decision: Decision | None = None
    approval: ApprovalDecision | None = None
    executed: bool = False  # the latest action; see `changed` for the whole incident
    action_output: str | None = None
    verify: VerifyResult | None = None
    reason: str | None = None
    seconds_to_recovery: float | None = None  # from the agent starting until verified
    report_path: str | None = None
    summary: IncidentSummary | None = None
    notes: list[str] = field(default_factory=list)
    earlier: list[Attempt] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.executed or bool(self.earlier)


def action_call(act: ProposedAction, reason: str) -> tuple[str, dict]:
    args: dict = {"service": act.service, "reason": (reason or "agent fix")[:200]}
    if len(args["reason"]) < 5:
        args["reason"] = "agent proposed fix"
    if act.tool == "scale_service":
        args["replicas"] = act.replicas
    return act.tool, args


class Responder:
    def __init__(
        self,
        llm: LLMProvider,
        ctx: ToolContext,
        approver: Approver,
        policy: Policy | None = None,
        verifier: Verifier | None = None,
        summarize: bool = False,  # off in the evaluation: one more model call per incident
    ):
        self.ctx = ctx
        self.llm = llm
        self.summarize = summarize
        self.investigator = Investigator(llm, ctx)
        self.approver = approver
        self.policy = policy or Policy(ctx.settings)
        self.verifier = verifier or Verifier(ctx)

    def respond(self, incident: Incident) -> ResponseResult:
        t0 = time.monotonic()
        inv = self.investigator.investigate(incident, write_report=False)
        audit = self.investigator.audit
        res = ResponseResult(inv, status="escalated")

        def finish(status: str, reason: str | None = None) -> ResponseResult:
            res.status, res.reason = status, reason
            audit.write("response_end", status=status, reason=reason, executed=res.changed)
            if self.summarize:
                res.summary = summarize(self.llm, res, audit)
            res.report_path = self._report(res)
            return res

        if inv.status != "diagnosed" or inv.diagnosis is None:
            return finish("escalated", inv.escalation_reason or "investigation did not finish")
        d = inv.diagnosis
        act = d.proposed_action
        if act.tool == "none":
            audit.write("action_skipped", reason="model judged no action needed")
            return finish("no_action", "no action needed (judged a false alarm or self-healing)")

        self._try_fix(res, incident.id, d, audit)
        while res.status == "not_recovered" and len(res.earlier) + 1 < self.ctx.settings.max_fixes:
            if not self._try_again(res, incident.id, audit):
                break
        if res.status == "recovered":
            res.seconds_to_recovery = round(time.monotonic() - t0, 1)
        return finish(res.status, res.reason)

    def _try_fix(self, res: ResponseResult, incident_id: str, d: Diagnosis, audit) -> None:
        evidence = [f"[{e.observation}] {e.fact}" for e in d.hypotheses[0].evidence]
        self.carry_out(res, incident_id, d.proposed_action, d.summary, d.rationale, evidence, audit)

    def _try_again(self, res: ResponseResult, incident_id: str, audit) -> bool:
        """The fix ran but did not work: investigate again and run one different fix.
        Returns False if no second fix was run, with the reason in res.reason."""
        first = Attempt(res.action, res.approval, res.action_output, res.verify)
        failed = res.verify.line()
        tried = [a.action for a in res.earlier] + [res.action]
        try:
            d = self.investigator.reconsider(res.investigation, tried, failed)
        except Escalation as exc:
            res.reason = f"{failed}; no second fix: {exc}"
            return False
        # Some fixes just take longer than the verification waits. Look before acting again.
        service = res.action["service"]
        now = self.verifier.check(service)
        if not now["alerts"] and now["smoke"] and now["service_ok"]:
            v = self.verifier.verify(service)
            audit.write("verify", recovered=v.recovered, seconds=round(v.seconds, 1), last=v.last)
            if v.recovered:
                res.verify, res.status, res.reason = v, "recovered", None
                res.notes.append("The first fix worked, but only after the verification had ended.")
                return False
        if d.proposed_action.tool == "none":
            res.reason = f"{failed}; the agent found no other fix"
            return False
        res.earlier.append(first)
        res.approval = res.action_output = res.verify = res.decision = None
        res.executed = False
        self._try_fix(res, incident_id, d, audit)
        if res.status == "escalated":  # refused or rejected, but the first fix did run
            res.status = "not_recovered"
            res.reason = f"the first fix did not work and the second was not run: {res.reason}"
        return True

    def carry_out(
        self,
        res: ResponseResult,
        incident_id: str,
        act: ProposedAction,
        summary: str,
        rationale: str,
        evidence: list[str],
        audit,
    ) -> None:
        """Policy check, approval, execution and verification for one proposed action.
        Sets res.status and res.reason. Also used for the baseline, so both systems
        go through exactly the same guardrails in the evaluation."""

        def stop(status: str, reason: str | None = None) -> None:
            res.status, res.reason = status, reason

        name, args = action_call(act, rationale)
        res.action = {"tool": name, **{k: v for k, v in args.items() if k != "reason"}}
        try:
            tool, parsed = parse_call(name, args)
        except ValidationError as exc:
            return stop("escalated", f"proposed action is invalid: {exc.errors()[0]['msg']}")

        touched = frozenset(a.action["service"] for a in res.earlier)
        decision = self.policy.check(tool, parsed, touched)
        res.decision = decision
        audit.write("policy_decision", action=res.action, **decision.__dict__)
        if not decision.allowed:
            return stop("escalated", f"policy refused {name}: {decision.reason}")

        if decision.needs_approval:
            req = ApprovalRequest(
                incident_id, name, dict(args), decision.risk, summary, rationale, evidence
            )
            approval = self.approver.approve(req)
            res.approval = approval
            audit.write("approval", **approval.__dict__)
            if not approval.approved:
                return stop("escalated", f"not approved ({approval.by}: {approval.note})")

        try:
            with self.policy.executing(parsed.service):
                audit.write("action_start", action=res.action)
                out = tool(parsed, self.ctx)
                res.executed = True
                res.action_output = out.summary
                audit.write("action_result", ok=out.ok, summary=out.summary, data=out.data)
        except PolicyDenied as exc:
            audit.write("policy_decision", allowed=False, rule="execute_time", reason=str(exc))
            return stop("escalated", f"stopped before executing: {exc}")

        v = self.verifier.verify(parsed.service)
        res.verify = v
        audit.write("verify", recovered=v.recovered, seconds=round(v.seconds, 1), last=v.last)
        if not v.recovered:
            return stop("not_recovered", v.line())
        return stop("recovered")

    def _report(self, res: ResponseResult) -> str | None:
        inv = res.investigation
        actions: list[str] = []

        def words(action: dict) -> str:
            args = " ".join(f"{k}={v}" for k, v in action.items() if k != "tool")
            return f"{action['tool']} {args}"

        def ran(a: Attempt | ResponseResult) -> str:
            who = f", approved by {a.approval.by}" if a.approval else ", automatic (low risk)"
            return f"Executed: {words(a.action)}{who}. Result: {a.action_output}"

        for a in res.earlier:
            actions.append(f"{ran(a)}. This did not work: {a.verify.line()}")
        if res.action:
            desc = words(res.action)
            if res.executed:
                actions.append(ran(res))
            else:
                actions.append(f"Proposed but NOT executed: {desc}.")
        elif res.status == "no_action":
            actions.append("No action taken: judged not to need one.")
        outcome = {
            "recovered": f"Recovered. {res.verify.line() if res.verify else ''}",
            "no_action": "No change made. A human should confirm the alert cleared.",
        }.get(res.status, f"Escalated to a human: {res.reason}")
        follow = list(res.notes)
        if res.seconds_to_recovery is not None:
            follow.append(
                f"Time from investigation start to verified recovery: "
                f"{res.seconds_to_recovery:.0f}s."
            )
        return self.investigator.write_report(
            inv, actions or None, outcome, follow, res.summary.text() if res.summary else None
        )
