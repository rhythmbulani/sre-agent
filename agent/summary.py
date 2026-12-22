"""The closing summary of an incident: what was wrong, what caused it, how it was solved.

The model writes the plain-language parts from facts that are already settled. How
it ended is never left to the model: that sentence is built here from the policy
decision, the approval and the verification, so a summary can't claim a fix that
was not run or not confirmed. If the model is unavailable or its reply is invalid,
the same summary is built from the diagnosis instead.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import Field

from agent.llm.base import LLMOutputError, LLMProvider, LLMUnavailable, Message
from agent.schemas import Cause, Strict

if TYPE_CHECKING:
    from agent.respond import ResponseResult

CAUSE_WORDS = {
    Cause.CRASH: "its process crashed",
    Cause.DEPENDENCY_DOWN: "it was down",
    Cause.BAD_CONFIG: "a bad config change was deployed to it",
    Cause.CPU_SATURATION: "it ran out of CPU",
    Cause.MEMORY_LEAK: "it leaked memory",
    Cause.CONNECTION_LEAK: "it leaked database connections",
    Cause.SLOW_DOWNSTREAM: "it answered too slowly",
}

SYSTEM = (
    "You explain a finished incident to someone who was not there. Use only the facts "
    "given. Plain, short sentences: no jargon, no metric names, no [n] references. "
    "The incident is over, so never write that something happened some time 'ago'.\n"
    "issue: what went wrong, based on the alerts, as users saw it (1-2 sentences).\n"
    "cause: what caused it and which facts show that (1-2 sentences).\n"
    "Do not say whether it was fixed; that is added separately."
)
EXAMPLE_FACTS = (
    "alerts: ServiceDown on payments: payments is not answering /metrics\n"
    "diagnosis: Orders fail because payments is down.\n"
    "most likely cause: payments: it was down\n"
    "evidence: payments container exited 40s ago; orders logs: 52 'payments call failed' errors"
)
EXAMPLE_REPLY = (
    '{"issue": "Customers could not check out, because orders could not take payments.", '
    '"cause": "The payments service had stopped. Its container exited just before the errors '
    'began, and orders logged 52 failed calls to it."}'
)


class SummaryText(Strict):
    issue: str = Field(..., min_length=10, max_length=400)
    cause: str = Field(..., min_length=10, max_length=400)


class IncidentSummary(SummaryText):
    resolution: str
    written_by: str  # model name, or "template" when the model could not write it

    def text(self) -> str:
        return (
            f"**What was the issue:** {self.issue}\n\n"
            f"**What caused it:** {self.cause}\n\n"
            f"**How it was solved:** {self.resolution}"
        )


def _action_words(action: dict) -> str:
    service = action["service"]
    return {
        "restart_service": f"restarted {service}",
        "rollback_config": f"rolled back the last config change of {service}",
        "scale_service": f"scaled {service} to {action.get('replicas')} copies",
    }[action["tool"]]


def _did(attempt) -> str:
    text = _action_words(attempt.action)
    if attempt.approval:
        by = attempt.approval.by
        text += f" after {'a human' if by == 'human' else f'the {by}'} approved it"
    return text


def _still(verify) -> str:
    alerts = ", ".join(verify.last.get("alerts", [])) if verify else ""
    return f"alerts still firing: {alerts}" if alerts else "the system was not healthy again"


def _after_second_try(res: ResponseResult) -> str:
    first = res.earlier[0]
    start = f"The agent first {_did(first)}, but that did not fix it ({_still(first.verify)})."
    if res.status == "recovered":
        return (
            f"{start} It looked again and {_did(res)}. The alerts then cleared and a test order "
            f"went through, confirmed {res.verify.seconds:.0f} seconds after the second fix."
        )
    if not res.executed:
        why = (res.reason or "the agent could not finish").rstrip(".")
        return f"Not solved. {start} A human needs to look: {why}."
    return (
        f"Not solved. {start} It looked again and {_did(res)}, which did not fix it either "
        f"({_still(res.verify)}). The agent stopped and handed over to a human."
    )


def resolution(res: ResponseResult) -> str:
    """How it ended, from recorded facts only."""
    if res.status == "no_action":
        return "Nothing was changed: the agent judged that no fix was needed."
    if res.earlier:
        return _after_second_try(res)
    if not res.executed:
        why = (res.reason or "the agent could not finish").rstrip(".")
        return f"Not solved by the agent. Nothing was changed, and a human needs to look: {why}."
    did = f"The agent {_did(res)}"
    if res.status == "recovered":
        return (
            f"{did}. The alerts then cleared and a test order went through, "
            f"confirmed {res.verify.seconds:.0f} seconds after the fix."
        )
    return (
        f"Not solved. {did}, but that did not fix it ({_still(res.verify)}), so the cause "
        "above may be wrong. The agent stopped and handed over to a human."
    )


def _facts(res: ResponseResult) -> str:
    inv = res.investigation
    d = inv.diagnosis
    top = d.hypotheses[0]
    alerts = "; ".join(
        f"{a.name} on {a.service}" + (f": {a.summary}" if a.summary else "")
        for a in inv.incident.alerts[:4]
    )
    lines = [
        f"alerts: {alerts}",
        f"diagnosis: {d.summary}",
        f"most likely cause: {_cause(top)}",
        "evidence: " + "; ".join(e.fact for e in top.evidence),
    ]
    return "\n".join(lines)


def _cause(top) -> str:
    if top.cause == Cause.NONE:
        return "no real problem found"
    return f"{top.service}: {CAUSE_WORDS[top.cause]}"


def _template(res: ResponseResult) -> SummaryText:
    d = res.investigation.diagnosis
    alerts = ", ".join(f"{a.name} on {a.service}" for a in res.investigation.incident.alerts)
    if d is None:
        return SummaryText(
            issue=f"These alerts fired: {alerts}."[:400],
            cause="Unknown: the agent did not reach a diagnosis.",
        )
    top = d.hypotheses[0]
    evidence = "; ".join(e.fact for e in top.evidence)
    issue = d.summary if len(d.summary) >= 10 else f"These alerts fired: {alerts}."
    return SummaryText(issue=issue[:400], cause=f"{_cause(top)} ({evidence})."[:400])


def summarize(llm: LLMProvider, res: ResponseResult, audit) -> IncidentSummary:
    """One model call, no retry: a missing summary must never hold up or fail a response."""
    text, by = None, "template"
    if res.investigation.diagnosis is not None:
        messages = [
            Message("system", SYSTEM),
            Message("user", EXAMPLE_FACTS),
            Message("assistant", EXAMPLE_REPLY),
            Message("user", _facts(res)),
        ]
        try:
            out = llm.complete(messages, SummaryText)
            text, by = out.parsed, llm.name
            audit.write(
                "llm_call",
                stage="summary",
                attempt=1,
                messages=[m.__dict__ for m in messages],
                raw=out.raw,
                prompt_tokens=out.prompt_tokens,
                completion_tokens=out.completion_tokens,
                seconds=round(out.seconds, 2),
            )
        except LLMOutputError as exc:
            audit.write("llm_invalid", stage="summary", attempt=1, error=str(exc), raw=exc.raw)
        except LLMUnavailable as exc:
            audit.write("llm_invalid", stage="summary", attempt=1, error=str(exc), raw="")
    text = text or _template(res)
    summary = IncidentSummary(**text.model_dump(), resolution=resolution(res), written_by=by)
    audit.write("summary", **summary.model_dump())
    return summary
