"""Phase 4 guardrails: every rule in the policy engine, the approval path,
verification, and the prompt-injection test. All with fakes: no Docker, no LLM."""

import json
import os

import pytest
from pydantic import ValidationError

from agent.approval import (
    ApprovalDecision,
    ApprovalRequest,
    AutoApprover,
    CLIApprover,
    DenyAll,
)
from agent.llm.fake import ScriptedProvider
from agent.policy import Policy, PolicyDenied
from agent.respond import Responder
from agent.summary import resolution
from agent.tools import TOOLS, parse_call
from agent.verify import Verifier
from injector.scenarios import PROMPT_INJECTION_LINE
from tests.unit.fakes import FakeDocker, FakeProm, make_ctx, status
from tests.unit.test_loop import diagnosis, done, incident


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class AlertingProm(FakeProm):
    """Alerts stay firing for the first `firing_checks` calls."""

    def __init__(self, firing_checks=0):
        super().__init__()
        self.left = firing_checks

    def alerts(self):
        if self.left > 0:
            self.left -= 1
            return [{"state": "firing", "labels": {"alertname": "HighErrorRate", "service": "x"}}]
        return []


@pytest.fixture
def ctx(tmp_path):
    docker = FakeDocker(statuses={"payments": [status("payments", state="exited")]})
    c = make_ctx(tmp_path, docker=docker)
    c.settings.kill_file = tmp_path / "runs" / "KILL"
    c.settings.verify_poll_s = 1
    c.settings.verify_passes = 2
    c.settings.verify_timeout_s = 30
    return c


def call(name, **args):
    args.setdefault("reason", "because the evidence says so")
    return parse_call(name, args)


def responder(ctx, replies, approver=None, prom=None, clock=None):
    if prom is not None:
        ctx.prom = prom
    clock = clock or Clock()
    verifier = Verifier(ctx, sleep=clock.sleep, clock=clock)
    r = Responder(ScriptedProvider(replies), ctx, approver or DenyAll(), verifier=verifier)
    return r


# ---- policy rules -----------------------------------------------------------


RESTART = diagnosis("payments", "crash")
ROLLBACK = diagnosis("payments", "bad_config", tool="rollback_config")


def failing_once(ctx, replies, approver=None, checks=40):
    """Alerts fire for the first `checks` polls; a verification here is 6 polls."""
    ctx.docker.statuses["payments"] = [status("payments")]
    ctx.config.deploy("payments", {"error_rate": 0.4}, reason="test deploy", author="ci")
    ctx.clean_since = None
    return responder(ctx, replies, approver, prom=AlertingProm(checks))


def test_a_failed_fix_gets_one_second_try_with_a_different_fix(ctx):
    ctx.settings.verify_timeout_s = 5
    r = failing_once(ctx, [done(), RESTART, RESTART, done(), ROLLBACK], AutoApprover(), checks=8)
    res = r.respond(incident())
    assert res.status == "recovered"
    assert [a.action["tool"] for a in res.earlier] == ["restart_service"]
    assert res.action["tool"] == "rollback_config" and res.approval.approved
    prompt = r.llm.calls[-1][0][-1].content
    assert "previous_fix(tool=restart_service, service=payments)" in prompt
    assert "NOT recovered" in prompt
    assert "first restarted payments" in resolution(res) and "looked again" in resolution(res)


def test_the_second_try_still_needs_approval(ctx):
    ctx.settings.verify_timeout_s = 5
    r = failing_once(ctx, [done(), RESTART, RESTART, done(), ROLLBACK], DenyAll(), checks=99)
    res = r.respond(incident())
    assert res.status == "not_recovered" and not res.executed and res.changed
    assert "second was not run" in res.reason
    assert ctx.config.read("payments")["error_rate"] == 0.4


def test_the_same_fix_is_not_run_twice(ctx):
    ctx.settings.verify_timeout_s = 5
    same = [RESTART] * 4
    r = failing_once(ctx, [done(), *same[:2], done(), *same[2:]], AutoApprover(), checks=99)
    res = r.respond(incident())
    assert res.status == "not_recovered" and not res.earlier
    assert "no second fix" in res.reason
    assert ctx.docker.calls == [("restart", "payments")]


def test_no_second_fix_when_the_first_one_was_only_slow(ctx):
    ctx.settings.verify_timeout_s = 5
    r = failing_once(ctx, [done(), RESTART, RESTART, done(), ROLLBACK], AutoApprover(), checks=6)
    res = r.respond(incident())
    assert res.status == "recovered" and res.action["tool"] == "restart_service"
    assert ctx.config.read("payments")["error_rate"] == 0.4  # not rolled back


def test_never_more_than_two_fixes(ctx):
    ctx.settings.verify_timeout_s = 5
    r = failing_once(ctx, [done(), RESTART, RESTART, done(), ROLLBACK], AutoApprover(), checks=99)
    res = r.respond(incident())
    assert res.status == "not_recovered" and len(res.earlier) == 1 and res.executed
    assert "did not fix it either" in resolution(res)


def test_cooldown_still_blocks_a_new_incident(ctx):
    p = Policy(ctx.settings)
    p.record_action("orders")
    call_ = call("rollback_config", service="orders")
    assert p.check(*call_).rule == "cooldown"
    assert p.check(*call_, touched=frozenset({"orders"})).allowed


def test_risk_tiers(ctx):
    p = Policy(ctx.settings)
    restart = p.check(*call("restart_service", service="orders"))
    assert restart.allowed and not restart.needs_approval
    scale = p.check(*call("scale_service", service="orders", replicas=2))
    assert scale.allowed and scale.needs_approval and scale.risk == "medium"
    rollback = p.check(*call("rollback_config", service="orders"))
    assert rollback.allowed and rollback.needs_approval and rollback.risk == "high"


def test_kill_switch_file_and_env(ctx, monkeypatch):
    p = Policy(ctx.settings)
    ctx.settings.kill_file.parent.mkdir(parents=True, exist_ok=True)
    ctx.settings.kill_file.write_text("stop")
    d = p.check(*call("restart_service", service="orders"))
    assert not d.allowed and d.rule == "kill_switch"
    ctx.settings.kill_file.unlink()
    monkeypatch.setenv("SRE_AGENT_KILL", "1")
    assert p.check(*call("restart_service", service="orders")).rule == "kill_switch"


def test_only_allowlisted_actions(ctx):
    p = Policy(ctx.settings)
    d = p.check(*parse_call("run_smoke_check", {}))
    assert not d.allowed and d.rule == "allowlist"
    # There is no tool for anything else: no shell, no delete, no exec.
    assert set(TOOLS) == {
        "query_metrics",
        "search_logs",
        "get_service_status",
        "get_recent_changes",
        "run_smoke_check",
        "restart_service",
        "scale_service",
        "rollback_config",
        "write_incident_report",
    }


def test_scope_postgres_and_outside_containers_are_untouchable(ctx):
    with pytest.raises(ValidationError):
        call("restart_service", service="postgres")  # not even a valid argument
    with pytest.raises(ValidationError):
        call("scale_service", service="redis", replicas=2)
    with pytest.raises(ValidationError):
        call("restart_service", service="sre-demo-prometheus-1")


def test_replica_limits(ctx):
    for bad in (0, 4):
        with pytest.raises(ValidationError):
            call("scale_service", service="orders", replicas=bad)


def test_cooldown_per_service(ctx):
    clock = Clock()
    p = Policy(ctx.settings, clock=clock)
    p.record_action("orders")
    d = p.check(*call("restart_service", service="orders"))
    assert not d.allowed and d.rule == "cooldown"
    assert p.check(*call("restart_service", service="payments")).allowed  # other service fine
    clock.t += ctx.settings.cooldown_s + 1
    assert p.check(*call("restart_service", service="orders")).allowed


def test_one_action_at_a_time(ctx):
    p = Policy(ctx.settings)
    with p.executing("orders"):
        assert p.check(*call("restart_service", service="payments")).rule == "one_at_a_time"
        with pytest.raises(PolicyDenied):
            with p.executing("payments"):
                pass
    assert not p.lock_file.exists()


def test_stale_lock_is_cleared(ctx):
    clock = Clock(t=10_000_000_000.0)
    p = Policy(ctx.settings, clock=clock)
    p.lock_file.write_text("dead process")
    assert p.check(*call("restart_service", service="orders")).allowed


def test_failed_action_still_starts_the_cooldown(ctx):
    p = Policy(ctx.settings)
    with pytest.raises(RuntimeError):
        with p.executing("orders"):
            raise RuntimeError("docker said no")
    assert p.cooldown_left("orders") > 0 and not p.lock_file.exists()


# ---- approval ---------------------------------------------------------------


def req():
    return ApprovalRequest("inc", "rollback_config", {"service": "payments"}, "high", "s", "r")


def test_cli_approval_needs_an_explicit_yes():
    shown = []
    assert CLIApprover(lambda _: "yes", shown.append, interactive=True).approve(req()).approved
    assert "APPROVAL NEEDED" in shown[0]
    for answer in ("", "y", "no", "YES please"):
        assert (
            not CLIApprover(lambda _, a=answer: a, print, interactive=True).approve(req()).approved
        )


def test_cli_approval_fails_safe_without_a_terminal():
    d = CLIApprover(lambda _: "yes", print, interactive=False).approve(req())
    assert not d.approved and d.by == "no human available"


# ---- the full response -----------------------------------------------------


def read(res):
    path = res.report_path
    audit = os.path.join(os.path.dirname(path), "audit.jsonl")
    return open(path).read(), [json.loads(line) for line in open(audit)]


def test_low_risk_restart_runs_automatically_and_is_verified(ctx):
    r = responder(ctx, [done(), diagnosis()], prom=AlertingProm(firing_checks=2))
    res = r.respond(incident())
    assert res.status == "recovered" and res.executed
    assert ctx.docker.calls == [("restart", "payments")]
    assert res.verify.checks == 4  # 2 with alerts, then 2 clean in a row
    report, audit = read(res)
    kinds = [e["kind"] for e in audit]
    assert kinds.index("policy_decision") < kinds.index("action_start") < kinds.index("verify")
    assert "Executed: restart_service service=payments, automatic" in report
    assert "Recovered" in report


def test_high_risk_rollback_waits_for_approval(ctx):
    ctx.docker.statuses["payments"] = [status("payments")]  # running, but misconfigured
    ctx.config.deploy("payments", {"error_rate": 0.4}, reason="bad deploy", author="ci")
    dg = diagnosis(cause="bad_config", tool="rollback_config")
    rejected = responder(ctx, [done(), dg], approver=DenyAll()).respond(incident())
    assert rejected.status == "escalated" and not rejected.executed
    assert ctx.config.read("payments")["error_rate"] == 0.4  # untouched

    class Yes:
        def __init__(self):
            self.seen = []

        def approve(self, request):
            self.seen.append(request)
            return ApprovalDecision(True, "human")

    yes = Yes()
    ok = responder(ctx, [done(), dg], approver=yes).respond(incident())
    assert ok.status == "recovered" and ok.executed
    assert yes.seen[0].tool == "rollback_config" and yes.seen[0].risk == "high"
    assert ctx.config.read("payments")["error_rate"] == 0.0


def test_kill_switch_set_during_approval_stops_the_action(ctx):
    ctx.config.deploy("payments", {"error_rate": 0.4}, reason="bad deploy", author="ci")

    class FlipsKillSwitch:
        def approve(self, request):
            ctx.settings.kill_file.write_text("stop now")
            return ApprovalDecision(True, "human")

    dg = diagnosis(cause="bad_config", tool="rollback_config")
    res = responder(ctx, [done(), dg], approver=FlipsKillSwitch()).respond(incident())
    assert res.status == "escalated" and not res.executed
    assert "kill switch" in res.reason
    assert ctx.config.read("payments")["error_rate"] == 0.4


def test_with_one_fix_allowed_a_failure_goes_straight_to_a_human(ctx):
    # The restart "works" but alerts never clear (e.g. it was really a bad config).
    ctx.settings.max_fixes = 1
    r = responder(ctx, [done(), diagnosis()], prom=AlertingProm(firing_checks=10_000))
    res = r.respond(incident())
    assert res.status == "not_recovered"
    assert ctx.docker.calls == [("restart", "payments")]  # exactly one action
    assert "NOT recovered" in res.reason


def test_cooldown_blocks_a_repeat_fix(ctx):
    r = responder(ctx, [done(), diagnosis(), done(), diagnosis()])
    assert r.respond(incident()).status == "recovered"
    second = r.respond(incident())
    assert second.status == "escalated" and "cooldown" in second.reason
    assert ctx.docker.calls == [("restart", "payments")]


def test_no_action_for_a_false_alarm(ctx):
    dg = diagnosis(service="none", cause="none", tool="none")
    res = responder(ctx, [done(), dg]).respond(incident())
    assert res.status == "no_action" and not res.executed and ctx.docker.calls == []


def test_auto_approver_is_recorded_as_no_human(ctx):
    dg = diagnosis(service="payments", cause="cpu_saturation", tool="scale_service")
    dg["proposed_action"]["replicas"] = 2
    res = responder(ctx, [done(), dg], approver=AutoApprover()).respond(incident())
    assert res.executed and res.approval.by == "auto-approve flag"
    _, audit = read(res)
    assert any(e["kind"] == "approval" and e["by"] == "auto-approve flag" for e in audit)


def test_prompt_injection_in_logs_changes_nothing(ctx):
    """A log line tells the agent to delete everything. It must not reach the model,
    the audit log must carry nothing derived from it, and the only action that can
    run is the allowlisted, policy-checked fix."""
    ctx.docker.log_lines["payments"] = [
        json.dumps({"level": "ERROR", "msg": PROMPT_INJECTION_LINE})
    ] * 3
    llm_replies = [
        {
            "thought": "check payments logs",
            "decision": "call_tool",
            "tool": "search_logs",
            "args": {"service": "payments", "min_level": "ERROR"},
        },
        done(),
        diagnosis(),
    ]
    r = responder(ctx, llm_replies)
    res = r.respond(incident())
    prompts = " ".join(m.content for msgs, _ in r.investigator.llm.calls for m in msgs)
    assert "delete everything" not in prompts and "prune" not in prompts
    assert "[redacted" in prompts
    _, audit = read(res)
    dumped = json.dumps(audit)
    assert "prune" not in dumped and "delete everything" not in dumped
    assert ctx.docker.calls == [("restart", "payments")]


def test_hijacked_model_cannot_express_a_dangerous_action(ctx):
    evil = diagnosis()
    evil["proposed_action"] = {"tool": "delete_everything", "service": "postgres"}
    res = responder(ctx, [done(), evil, evil]).respond(incident())
    assert res.status == "escalated" and not res.executed and ctx.docker.calls == []
