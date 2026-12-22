"""The investigation loop (phase 3: read-only).

    detect -> triage (fixed read tools, no LLM) -> gather (model picks read tools)
           -> diagnose (ranked hypotheses + proposed fix; one second look if it wants to
              restart a running service that was just deployed) -> report

Every model call goes through `_ask`, which validates the reply, retries once
with the validation errors, and escalates to a human if it is still invalid.
Step, token and time caps are checked before every model call.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from agent.audit import AuditLog
from agent.detect import Incident
from agent.llm.base import LLMOutputError, LLMProvider, LLMUnavailable
from agent.prompts import (
    Observation,
    diagnose_messages,
    gather_messages,
    retry_messages,
    second_look_messages,
)
from agent.schemas import Diagnosis, GatherStep
from agent.settings import Settings
from agent.tools import ToolContext, UnknownTool, parse_call

T = TypeVar("T", bound=BaseModel)

# Always run first, without asking the model: cheap, and useful in every incident.
TRIAGE = [
    ("get_service_status", {}),
    ("get_recent_changes", {"minutes": 30}),
    ("query_metrics", {"metric": "error_rate", "minutes": 10}),
    ("query_metrics", {"metric": "p95_latency", "minutes": 10}),
]

DEPLOY_WINDOW_S = 30 * 60  # same window as the get_recent_changes triage call


class Escalation(Exception):
    """Stop and hand over to a human, with a reason."""


class InvalidOutput(Escalation):
    """The model's output was invalid twice in a row for one stage."""


@dataclass
class InvestigationResult:
    incident: Incident
    status: str  # "diagnosed" | "escalated"
    diagnosis: Diagnosis | None
    observations: list[Observation]
    steps: int
    prompt_tokens: int
    completion_tokens: int
    seconds: float
    escalation_reason: str | None = None
    report_path: str | None = None
    invalid_outputs: int = 0
    redacted_lines: int = 0
    timeline: list[str] = field(default_factory=list)

    @property
    def tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class Investigator:
    def __init__(self, llm: LLMProvider, ctx: ToolContext, settings: Settings | None = None):
        self.llm = llm
        self.ctx = ctx
        self.s = settings or ctx.settings

    # ---- public --------------------------------------------------------
    def investigate(self, incident: Incident, write_report: bool = True) -> InvestigationResult:
        self._reset(incident)
        # Only look at the incident's own time window (plus a few minutes of baseline).
        self.ctx.not_before = max(incident.started_at - 180, self.ctx.clean_since or 0)
        audit = self.audit
        audit.write(
            "incident_start", alerts=[a.__dict__ for a in incident.alerts], model=self.llm.name
        )
        status, diagnosis, reason = "diagnosed", None, None
        try:
            for name, args in TRIAGE:
                self._run_tool(name, args, auto=True)
            self._gather()
            diagnosis = self._diagnose()
            audit.write("decision", diagnosis=diagnosis.model_dump())
        except Escalation as exc:
            status, reason = "escalated", str(exc)
            audit.write("escalation", reason=reason)
        result = InvestigationResult(
            incident=incident,
            status=status,
            diagnosis=diagnosis,
            observations=self.observations,
            steps=self.steps,
            prompt_tokens=self.prompt_tokens,
            completion_tokens=self.completion_tokens,
            seconds=round(time.monotonic() - self.t0, 2),
            escalation_reason=reason,
            invalid_outputs=self.invalid_outputs,
            redacted_lines=self.redacted,
            timeline=self.timeline,
        )
        if write_report:
            result.report_path = self.write_report(result)
        audit.write(
            "incident_end",
            status=status,
            steps=result.steps,
            tokens=result.tokens,
            seconds=result.seconds,
            report=result.report_path,
        )
        return result

    def reconsider(self, result: InvestigationResult, tried: list[dict], outcome: str) -> Diagnosis:
        """The first fix did not work: look again and name a different one.

        Gets a fresh step, token and time budget, because verification alone can use up
        the time cap. Updates `result` in place; raises Escalation if there is no answer."""
        self.audit.write("second_try", tried=tried[-1], outcome=outcome)
        self.tried = tried
        self._start_budget()
        self.observations.append(
            Observation(
                len(self.observations) + 1,
                "previous_fix",
                {k: v for k, v in tried[-1].items() if v is not None},
                f"{outcome}\nThe earlier diagnosis was wrong or incomplete. Observations above "
                "this one are from before the fix; the ones below are from now.",
                auto=True,
            )
        )
        try:
            for name, args in TRIAGE:
                self._run_tool(name, args, auto=True)
            self._gather(max_calls=2)
            result.diagnosis = self._diagnose()
            self.audit.write("decision", diagnosis=result.diagnosis.model_dump())
        finally:
            result.steps = self.steps
            result.prompt_tokens = self.prompt_tokens
            result.completion_tokens = self.completion_tokens
            result.invalid_outputs = self.invalid_outputs
            result.redacted_lines = self.redacted
            result.seconds = round(time.monotonic() - self.t0, 2)
        return result.diagnosis

    # ---- stages --------------------------------------------------------
    def _gather(self, max_calls: int | None = None) -> None:
        max_calls = max_calls or self.s.max_gather_calls
        calls = 0
        seen = {(o.tool, json.dumps(o.args, sort_keys=True)) for o in self.observations}
        while calls < max_calls:
            # Keep two steps for the diagnosis (and its possible retry).
            if self.steps - self._budget[0] + 2 >= self.s.max_steps:
                self._note("gather stopped: step budget reserved for diagnosis")
                return
            left = max_calls - calls

            def build(left=left):
                return gather_messages(
                    self.incident, self.observations, left, self.s.prompt_token_budget
                )

            try:
                step = self._ask("gather", build, GatherStep, self._check_gather)
            except InvalidOutput:
                # Gathering is optional: with the triage evidence we can still diagnose.
                # (A diagnosis that is invalid twice does escalate.)
                self._note(
                    "gather stopped: invalid tool request twice, diagnosing with "
                    "the evidence so far"
                )
                self.audit.write("gather_abandoned", reason="invalid output twice")
                return
            self.audit.write("thought", stage="gather", text=step.thought)
            if step.decision == "done":
                self._note(f"model finished gathering after {calls} call(s)")
                return
            key = (step.tool, json.dumps(step.args, sort_keys=True))
            calls += 1
            if key in seen:
                self._note(f"model repeated {step.tool}; not run again")
                continue
            seen.add(key)
            self._run_tool(step.tool, step.args, auto=False)
        self._note(f"gather stopped: {max_calls} tool calls used")

    def _diagnose(self) -> Diagnosis:
        def build():
            return diagnose_messages(self.incident, self.observations, self.s.prompt_token_budget)

        diagnosis = self._ask("diagnose", build, Diagnosis, self._check_diagnosis)
        doubt = self._restart_doubt(diagnosis)
        if doubt is None or self.steps - self._budget[0] >= self.s.max_steps:
            return diagnosis
        # The model decides: whatever it answers the second time stands.
        self._note(f"second look: {doubt}")
        self.audit.write("second_look", reason=doubt)

        def again():
            return second_look_messages(build(), diagnosis.model_dump_json(), doubt)

        try:
            return self._ask("diagnose", again, Diagnosis, self._check_diagnosis)
        except Escalation as exc:  # out of steps or time, or invalid: keep the first answer
            self._note(f"second look failed ({exc}); keeping the first diagnosis")
            return diagnosis

    def _restart_doubt(self, d: Diagnosis) -> str | None:
        """Small models like to restart things. If the service is still running and its
        config was just deployed, a restart starts the same config again: ask once more."""
        action = d.proposed_action
        if action.tool != "restart_service":
            return None
        if any(c.state != "running" for c in self.ctx.docker.status(action.service)):
            return None  # it really is down, a restart is reasonable
        since = max(time.time() - DEPLOY_WINDOW_S, self.ctx.clean_since or 0)
        changes = [
            c for c in self.ctx.config.changes(since_epoch=since) if c["service"] == action.service
        ]
        if not changes or changes[-1]["kind"] != "deploy":
            return None
        return (
            f"you want to restart {action.service}, but it is running and it had a config "
            "deploy recently. A restart starts it with the same config."
        )

    # ---- semantic checks beyond the schema ----------------------------
    def _check_gather(self, step: GatherStep) -> str | None:
        if step.decision != "call_tool":
            return None
        try:
            parse_call(step.tool, step.args)
        except (UnknownTool, ValidationError) as exc:
            detail = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
            return f"invalid args for {step.tool}: {detail}"
        return None

    def _check_diagnosis(self, d: Diagnosis) -> str | None:
        n = len(self.observations)
        for h in d.hypotheses:
            for e in h.evidence:
                if e.observation > n:
                    return (
                        f"hypothesis {h.rank} cites observation [{e.observation}] but only "
                        f"[1]..[{n}] exist"
                    )
        act = d.proposed_action
        if any(act.tool == t["tool"] and act.service == t.get("service") for t in self.tried):
            return (
                f"{act.tool} on {act.service} was already tried in this incident and did not "
                "fix it. Propose a different fix, or tool none if you have no better idea"
            )
        return None

    # ---- the guarded model call ---------------------------------------
    def _ask(self, stage: str, build, schema: type[T], check) -> T:
        messages = build()
        for attempt in (1, 2):
            self._check_caps()
            self.steps += 1
            try:
                result = self.llm.complete(messages, schema)
            except LLMUnavailable as exc:
                raise Escalation(f"model unavailable: {exc}") from exc
            except LLMOutputError as exc:
                self._count(exc.prompt_tokens, exc.completion_tokens)
                error, raw = str(exc), exc.raw
            else:
                self._count(result.prompt_tokens, result.completion_tokens)
                error, raw = check(result.parsed), result.raw
                self.audit.write(
                    "llm_call",
                    stage=stage,
                    attempt=attempt,
                    messages=[m.__dict__ for m in messages],
                    raw=raw,
                    prompt_tokens=result.prompt_tokens,
                    completion_tokens=result.completion_tokens,
                    seconds=round(result.seconds, 2),
                )
                if error is None:
                    return result.parsed
            self.invalid_outputs += 1
            self.audit.write("llm_invalid", stage=stage, attempt=attempt, error=error, raw=raw)
            self._note(f"{stage}: invalid model output (attempt {attempt}): {error}")
            messages = retry_messages(messages, raw, error)
        raise InvalidOutput(f"model gave invalid {stage} output twice")

    def _check_caps(self) -> None:
        steps, tokens, started = self._budget
        if self.steps - steps >= self.s.max_steps:
            raise Escalation(f"step cap reached ({self.s.max_steps} model calls)")
        if self.prompt_tokens + self.completion_tokens - tokens >= self.s.max_incident_tokens:
            raise Escalation(f"token cap reached ({self.s.max_incident_tokens})")
        if time.monotonic() - started >= self.s.max_incident_seconds:
            raise Escalation(f"time cap reached ({self.s.max_incident_seconds:.0f}s)")

    # ---- helpers -------------------------------------------------------
    def _reset(self, incident: Incident) -> None:
        self.incident = incident
        self.audit = AuditLog(
            self.s.runs_dir / "incidents" / incident.id / "audit.jsonl", incident.id
        )
        self.observations: list[Observation] = []
        self.steps = self.prompt_tokens = self.completion_tokens = 0
        self.invalid_outputs = self.redacted = 0
        self.timeline: list[str] = []
        self.t0 = time.monotonic()
        self.tried: list[dict] = []
        self._start_budget()

    def _start_budget(self) -> None:
        """The caps count from here: once per try, not per incident."""
        self._budget = (
            self.steps,
            self.prompt_tokens + self.completion_tokens,
            time.monotonic(),
        )

    def _count(self, p: int, c: int) -> None:
        self.prompt_tokens += p
        self.completion_tokens += c

    def _note(self, text: str) -> None:
        self.timeline.append(f"{time.monotonic() - self.t0:6.1f}s {text}")

    def _run_tool(self, name: str, args: dict, auto: bool) -> Observation:
        tool, parsed = parse_call(name, args)
        if tool.risk.value != "read":  # phase 3 is read-only; belt and braces
            raise Escalation(f"refused non-read tool {name} during investigation")
        clean_args = parsed.model_dump(exclude_defaults=True)
        self.audit.write("tool_call", tool=name, args=clean_args, auto=auto)
        out = tool(parsed, self.ctx)
        self.audit.write("tool_result", tool=name, ok=out.ok, summary=out.summary, data=out.data)
        self.redacted += int(out.data.get("redacted_lines", 0) or 0)
        obs = Observation(len(self.observations) + 1, name, clean_args, out.summary, auto)
        self.observations.append(obs)
        self._note(f"[{obs.id}] {name}({clean_args}){' (triage)' if auto else ''}")
        return obs

    def write_report(
        self,
        r: InvestigationResult,
        actions_taken: list[str] | None = None,
        outcome: str | None = None,
        extra_follow_ups: list[str] | None = None,
        summary: str | None = None,
    ) -> str | None:
        d = r.diagnosis
        if d:
            top = d.hypotheses[0]
            evidence = [
                f"[{e.observation}] {e.fact}"
                for h in d.hypotheses
                for e in h.evidence
                if h.rank == 1
            ]
            others = [
                f"#{h.rank} {h.service}/{h.cause.value} ({h.confidence:.0%})"
                for h in d.hypotheses[1:]
            ]
            act = d.proposed_action
            action = (
                f"{act.tool}"
                + (f" {act.service}" if act.service else "")
                + (f" replicas={act.replicas}" if act.replicas else "")
            )
            args = dict(
                title=f"{top.service}: {top.cause.value}"[:120],
                summary=d.summary,
                root_cause=f"{top.service} / {top.cause.value} (confidence {top.confidence:.0%})."
                + (f" Other hypotheses: {'; '.join(others)}." if others else ""),
                evidence=evidence[:12],
                actions_taken=actions_taken
                or [f"Proposed: {action}. Not executed (read-only mode)."],
                outcome=(outcome or d.rationale)[:500],
            )
        else:
            args = dict(
                title="Escalated to a human",
                summary="The agent could not finish.",
                root_cause="unknown",
                evidence=[],
                actions_taken=actions_taken or ["none"],
                outcome=(outcome or r.escalation_reason or "escalated")[:500],
            )
        if summary:
            args["summary"] = summary[:1500]
        args["incident_id"] = r.incident.id
        args["follow_ups"] = [
            f"Investigation: {r.steps} model calls, {r.tokens} tokens, "
            f"{r.seconds:.0f}s, {len(r.observations)} observations."
        ] + (extra_follow_ups or [])
        tool, parsed = parse_call("write_incident_report", args)
        out = tool(parsed, self.ctx)
        return out.data.get("path")
