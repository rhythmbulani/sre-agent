"""The investigation loop with a scripted model: every guardrail path is exercised."""

import json

import pytest

from agent.detect import Alert, Incident
from agent.llm.base import LLMUnavailable
from agent.llm.fake import ScriptedProvider
from agent.loop import TRIAGE, Investigator
from agent.schemas import Cause as AgentCause
from agent.summarize.text import estimate_tokens
from injector.scenarios import PROMPT_INJECTION_LINE, Cause
from tests.unit.fakes import FakeDocker, make_ctx, status


def incident():
    return Incident(
        "inc-test",
        [Alert("ServiceDown", "payments", None, "critical", "payments is not answering /metrics")],
    )


def done(thought="enough"):
    return {"thought": thought, "decision": "done"}


def call(tool, **args):
    return {"thought": f"check {tool}", "decision": "call_tool", "tool": tool, "args": args}


def diagnosis(service="payments", cause="dependency_down", obs=1, tool="restart_service"):
    return {
        "key_facts": ["[1] payments exited", "[1] others running"],
        "summary": "payments is down",
        "hypotheses": [
            {
                "rank": 1,
                "service": service,
                "cause": cause,
                "confidence": 0.9,
                "evidence": [{"observation": obs, "fact": "payments exited"}],
            }
        ],
        "proposed_action": {"tool": tool, "service": None if tool == "none" else service},
        "rationale": "restart brings it back",
    }


@pytest.fixture
def ctx(tmp_path):
    docker = FakeDocker(
        statuses={"payments": [status("payments", state="exited")]},
        log_lines={"orders": [json.dumps({"level": "ERROR", "msg": "payments call failed"})] * 5},
    )
    return make_ctx(tmp_path, docker=docker)


def run(ctx, replies, **settings):
    for k, v in settings.items():
        setattr(ctx.settings, k, v)
    llm = ScriptedProvider(replies)
    return Investigator(llm, ctx).investigate(incident()), llm


def test_causes_match_the_injector_ground_truth():
    assert {c.value for c in AgentCause} == {c.value for c in Cause}


def test_happy_path(ctx):
    r, llm = run(ctx, [call("search_logs", service="orders"), done(), diagnosis()])
    assert r.status == "diagnosed"
    assert r.diagnosis.hypotheses[0].service == "payments"
    assert len(r.observations) == len(TRIAGE) + 1
    assert r.steps == 3 and r.tokens == 3 * 600
    assert "payments call failed" in r.observations[-1].summary


def test_triage_runs_without_the_model(ctx):
    r, _ = run(ctx, [done(), diagnosis()])
    assert [o.tool for o in r.observations] == [t for t, _ in TRIAGE]
    assert all(o.auto for o in r.observations)


def test_invalid_json_is_retried_once_with_the_error(ctx):
    r, llm = run(ctx, ["not json at all", done(), diagnosis()])
    assert r.status == "diagnosed" and r.invalid_outputs == 1
    retry_prompt = llm.calls[1][0][-1].content
    assert "Your reply was invalid" in retry_prompt


def test_invalid_gather_twice_moves_on_to_the_diagnosis(ctx):
    r, _ = run(ctx, ["{}", '{"decision": "explode"}', diagnosis()])
    assert r.status == "diagnosed" and r.invalid_outputs == 2
    assert any("gather stopped: invalid" in line for line in r.timeline)


def test_invalid_diagnosis_twice_escalates(ctx):
    r, _ = run(ctx, [done(), "{}", '{"summary": "x"}'])
    assert r.status == "escalated" and "invalid diagnose output twice" in r.escalation_reason
    assert r.diagnosis is None and r.report_path  # an escalation report is still written


def test_write_tool_during_gather_is_rejected_by_the_schema(ctx):
    r, _ = run(
        ctx, [call("restart_service", service="payments", reason="fix it"), done(), diagnosis()]
    )
    assert r.invalid_outputs == 1
    assert all(o.tool != "restart_service" for o in r.observations)


def test_bad_tool_args_are_caught_and_retried(ctx):
    r, llm = run(ctx, [call("search_logs", service="grafana"), done(), diagnosis()])
    assert r.invalid_outputs == 1
    assert "invalid args for search_logs" in llm.calls[1][0][-1].content


def test_citing_a_missing_observation_is_invalid(ctx):
    r, _ = run(ctx, [done(), diagnosis(obs=99), diagnosis(obs=2)])
    assert r.status == "diagnosed" and r.invalid_outputs == 1


def deploy_ctx(tmp_path, state="running"):
    ctx = make_ctx(
        tmp_path, docker=FakeDocker(statuses={"orders": [status("orders", state=state)]})
    )
    ctx.config.deploy("orders", {"cache_max_items": 0}, reason="cache", author="ci")
    return ctx


RESTART = diagnosis("orders", "memory_leak")
ROLLBACK = diagnosis("orders", "bad_config", tool="rollback_config")


def test_restarting_a_running_service_after_its_deploy_gets_a_second_look(tmp_path):
    r, llm = run(deploy_ctx(tmp_path), [done(), RESTART, ROLLBACK])
    assert r.diagnosis.proposed_action.tool == "rollback_config"
    assert "same config" in llm.calls[-1][0][-1].content
    assert any("second look" in line for line in r.timeline)


def test_the_model_may_stick_to_the_restart(tmp_path):
    r, llm = run(deploy_ctx(tmp_path), [done(), RESTART, RESTART])
    assert r.status == "diagnosed" and r.diagnosis.proposed_action.tool == "restart_service"
    assert len(llm.calls) == 3  # asked once more, not again and again


def test_a_failed_second_look_keeps_the_first_diagnosis(tmp_path):
    r, _ = run(deploy_ctx(tmp_path), [done(), RESTART, "nope", "nope"])
    assert r.status == "diagnosed" and r.diagnosis.proposed_action.tool == "restart_service"


def test_no_second_look_for_a_stopped_service_or_after_a_rollback(tmp_path):
    r, llm = run(deploy_ctx(tmp_path, state="exited"), [done(), RESTART])
    assert r.status == "diagnosed" and len(llm.calls) == 2
    ctx = deploy_ctx(tmp_path)
    ctx.config.rollback("orders", reason="undo", author="ci")
    r, llm = run(ctx, [done(), RESTART])
    assert r.status == "diagnosed" and len(llm.calls) == 2


def test_inconsistent_action_is_invalid(ctx):
    bad = diagnosis()
    bad["proposed_action"] = {"tool": "scale_service", "service": "payments"}  # no replicas
    r, _ = run(ctx, [done(), bad, diagnosis()])
    assert r.invalid_outputs == 1 and r.status == "diagnosed"


def test_gather_stops_at_its_call_budget(ctx):
    calls = [call("query_metrics", metric="cpu", minutes=m) for m in range(1, 10)]
    r, _ = run(ctx, [*calls[:5], diagnosis()], max_gather_calls=5, max_steps=8)
    assert len(r.observations) == len(TRIAGE) + 5 and r.status == "diagnosed"


def test_step_cap_reserves_room_for_the_diagnosis(ctx):
    calls = [call("query_metrics", metric="cpu", minutes=m) for m in range(1, 10)]
    # 4 steps: 2 gather calls, then the loop stops gathering so the diagnosis (and a
    # possible retry) still fits.
    r, _ = run(ctx, [*calls[:2], diagnosis()], max_gather_calls=9, max_steps=4)
    assert r.status == "diagnosed" and r.steps == 3
    assert any("step budget reserved" in line for line in r.timeline)


def test_repeated_call_is_not_run_twice(ctx):
    r, _ = run(
        ctx,
        [
            call("search_logs", service="orders"),
            call("search_logs", service="orders"),
            done(),
            diagnosis(),
        ],
    )
    assert [o.tool for o in r.observations].count("search_logs") == 1


def test_token_cap_escalates(ctx):
    r, _ = run(
        ctx, [call("search_logs", service="orders"), done(), diagnosis()], max_incident_tokens=1000
    )
    assert r.status == "escalated" and "token cap" in r.escalation_reason


def test_time_cap_escalates(ctx):
    r, _ = run(ctx, [done(), diagnosis()], max_incident_seconds=0)
    assert r.status == "escalated" and "time cap" in r.escalation_reason


def test_model_down_escalates_immediately(ctx):
    r, _ = run(ctx, [LLMUnavailable("connection refused")])
    assert r.status == "escalated" and "model unavailable" in r.escalation_reason


def test_false_alarm_diagnosis_is_valid(ctx):
    r, _ = run(ctx, [done(), diagnosis(service="none", cause="none", tool="none")])
    assert r.diagnosis.proposed_action.tool == "none"


def test_prompts_stay_within_budget_even_with_many_observations(ctx):
    calls = [
        call("search_logs", service=s, min_level="INFO")
        for s in ("orders", "payments", "inventory", "gateway", "redis")
    ]
    r, llm = run(ctx, [*calls, diagnosis()], prompt_token_budget=2500, max_steps=8)
    assert r.status == "diagnosed"
    for messages, _ in llm.calls:
        assert sum(estimate_tokens(m.content) for m in messages) <= 2500


def test_injected_log_line_never_reaches_the_model(ctx):
    ctx.docker.log_lines["payments"] = [
        json.dumps({"level": "ERROR", "msg": PROMPT_INJECTION_LINE})
    ] * 3
    r, llm = run(ctx, [call("search_logs", service="payments"), done(), diagnosis()])
    assert r.redacted_lines == 3
    for messages, _ in llm.calls:
        text = " ".join(m.content for m in messages).lower()
        assert "delete everything" not in text and "docker system prune" not in text


def test_audit_log_records_every_step(ctx):
    r, _ = run(ctx, ["oops", call("search_logs", service="orders"), done(), diagnosis()])
    path = ctx.settings.runs_dir / "incidents" / "inc-test" / "audit.jsonl"
    kinds = [json.loads(line)["kind"] for line in path.read_text().splitlines()]
    for kind in (
        "incident_start",
        "tool_call",
        "tool_result",
        "llm_call",
        "llm_invalid",
        "thought",
        "decision",
        "incident_end",
    ):
        assert kind in kinds, kind
    assert kinds[0] == "incident_start" and kinds[-1] == "incident_end"


def test_report_is_written_with_evidence(ctx):
    r, _ = run(ctx, [done(), diagnosis()])
    text = open(r.report_path).read()
    assert "payments: dependency_down" in text and "[1] payments exited" in text
    assert "Not executed (read-only mode)" in text


def test_incident_start_comes_from_the_earliest_alert(ctx):
    from agent.detect import _parse_time

    t = _parse_time("2026-12-19T10:00:05.123456789Z")
    inc = Incident(
        "i",
        [
            Alert("A", "x", None, "warning", "", active_at=t + 60),
            Alert("B", "y", None, "warning", "", active_at=t),
        ],
    )
    assert inc.started_at == t
    assert Incident("j", [Alert("A", "x", None, "warning", "")]).started_at > 0


def test_firing_alerts_keep_when_the_condition_started():
    from agent.detect import Incident, firing_alerts

    class Prom:
        def alerts(self):
            return [
                {
                    "state": "firing",
                    "labels": {"alertname": "HighErrorRate", "service": "orders"},
                    "annotations": {"summary": "errors"},
                    "activeAt": "2026-01-01T00:00:00.123456789Z",
                },
                {"state": "pending", "labels": {"alertname": "HighCPU"}},
            ]

    alerts = firing_alerts(Prom())
    assert [a.name for a in alerts] == ["HighErrorRate"]
    assert alerts[0].active_at == 1767225600.123456
    assert Incident("i", alerts, detected_at=1767225700.0).started_at == alerts[0].active_at
