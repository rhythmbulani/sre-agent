"""The closing summary: written by the model, but the ending always comes from facts."""

from agent.approval import AutoApprover
from agent.llm.base import LLMUnavailable
from agent.llm.fake import ScriptedProvider
from agent.respond import Responder
from agent.verify import Verifier
from tests.unit.test_loop import diagnosis, done, incident
from tests.unit.test_respond import AlertingProm, Clock, ctx, read  # noqa: F401 (fixture)

WRITTEN = {"issue": "Checkout was failing for users.", "cause": "Payments had stopped running."}


def respond(ctx, replies, approver=None, prom=None):  # noqa: F811
    if prom:
        ctx.prom = prom
    clock = Clock()
    return Responder(
        ScriptedProvider(replies),
        ctx,
        approver or AutoApprover(),
        verifier=Verifier(ctx, sleep=clock.sleep, clock=clock),
        summarize=True,
    ).respond(incident())


def test_recovered(ctx):  # noqa: F811
    res = respond(ctx, [done(), diagnosis(), WRITTEN])
    assert res.summary.issue == WRITTEN["issue"] and res.summary.written_by == "scripted"
    assert "restarted payments" in res.summary.resolution
    assert "test order went through" in res.summary.resolution
    report, audit = read(res)
    assert "**What caused it:** Payments had stopped running." in report
    assert audit[-1]["kind"] == "summary"


def test_a_failed_fix_is_never_called_solved(ctx):  # noqa: F811
    res = respond(ctx, [done(), diagnosis(), WRITTEN], prom=AlertingProm(firing_checks=10_000))
    assert res.status == "not_recovered"
    assert res.summary.resolution.startswith("Not solved.")
    assert "may be wrong" in res.summary.resolution and "HighErrorRate" in res.summary.resolution


def test_rejected_fix_says_nothing_was_changed(ctx):  # noqa: F811
    from agent.approval import DenyAll

    ctx.config.deploy("payments", {"error_rate": 0.4}, reason="bad deploy", author="ci")
    plan = diagnosis(cause="bad_config", tool="rollback_config")
    res = respond(ctx, [done(), plan, WRITTEN], approver=DenyAll())
    assert "Nothing was changed" in res.summary.resolution
    assert "not approved" in res.summary.resolution


def test_model_failure_falls_back_to_the_diagnosis(ctx):  # noqa: F811
    for bad in (LLMUnavailable("down"), "not json", {"issue": "x", "cause": "y"}):
        ctx.settings.cooldown_s = 0
        res = respond(ctx, [done(), diagnosis(), bad])
        assert res.status == "recovered" and res.summary.written_by == "template"
        assert "payments is down" in res.summary.issue and "payments" in res.summary.cause


def test_escalated_without_a_diagnosis(ctx):  # noqa: F811
    res = respond(ctx, ["bad", "bad", "bad", "bad"])
    assert res.status == "escalated"
    assert "did not reach a diagnosis" in res.summary.cause
    assert "a human needs to look" in res.summary.resolution
