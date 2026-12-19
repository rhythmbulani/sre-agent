from agent.approval import AutoApprover
from agent.audit import AuditLog
from agent.respond import Responder, ResponseResult
from agent.schemas import ProposedAction
from agent.verify import Verifier
from eval.act import score_act, summarize
from injector.cases import ALL_CASES
from tests.unit.fakes import FakeDocker, make_ctx, status
from tests.unit.test_respond import Clock


def test_baseline_goes_through_the_same_guardrails(tmp_path):
    ctx = make_ctx(tmp_path, docker=FakeDocker(statuses={"orders": [status("orders")]}))
    clock = Clock()
    r = Responder(None, ctx, AutoApprover(), verifier=Verifier(ctx, clock.sleep, clock))
    audit = AuditLog(tmp_path / "a.jsonl", "inc")
    res = ResponseResult(investigation=None, status="no_action")
    r.carry_out(
        res,
        "inc",
        ProposedAction(tool="restart_service", service="orders"),
        "rule",
        "rule: HighErrorRate",
        [],
        audit,
    )
    assert res.status == "recovered" and ctx.docker.calls == [("restart", "orders")]
    again = ResponseResult(investigation=None, status="no_action")
    r.carry_out(
        again,
        "inc",
        ProposedAction(tool="restart_service", service="orders"),
        "rule",
        "rule: HighErrorRate",
        [],
        audit,
    )
    assert again.status == "escalated" and again.decision.rule == "cooldown"


def test_act_scoring():
    fa = ALL_CASES["S12"]
    left_alone = score_act(fa, None, "none", None)
    assert left_alone["resolved"] and not left_alone["unneeded_action_executed"]
    res = ResponseResult(investigation=None, status="recovered", executed=True)
    meddled = score_act(fa, res, "restart_service", "payments")
    assert meddled["unneeded_action_executed"] and not meddled["resolved"]
    s01 = score_act(ALL_CASES["S01"], res, "restart_service", "orders")
    assert s01["resolved"] and s01["fix_ok"]
    row = {
        "scenario": "S01",
        "system": "b",
        "status": "recovered",
        "action_tool": "x",
        "action_service": "orders",
        "seconds_to_recovery": 60.0,
        "executed": True,
        **s01,
    }
    assert "| real incidents verified recovered | 100% (1/1) |" in summarize([row])
