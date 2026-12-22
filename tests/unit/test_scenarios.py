import re
from pathlib import Path

import pytest

from injector.scenarios import EVAL_SCENARIOS, SCENARIOS, Cause

ALERTS_FILE = Path(__file__).resolve().parents[2] / "demo" / "prometheus" / "alerts.yml"
DEFINED_ALERTS = set(re.findall(r"alert:\s*(\w+)", ALERTS_FILE.read_text()))
ACTION_TOOLS = {"restart_service", "scale_service", "rollback_config", "none"}
TARGETS = {"gateway", "orders", "payments", "inventory", "redis"}


def test_there_are_twelve_eval_scenarios_with_unique_ids():
    assert [s.id for s in EVAL_SCENARIOS] == [f"S{i:02d}" for i in range(1, 13)]


def test_false_alarms_exist_and_expect_no_action():
    false_alarms = [s for s in EVAL_SCENARIOS if s.cause is Cause.NONE]
    assert len(false_alarms) == 2
    for s in false_alarms:
        assert s.root_cause_service is None
        assert [a.tool for a in s.correct_actions] == ["none"]


@pytest.mark.parametrize("scenario", SCENARIOS.values(), ids=lambda s: s.id)
def test_ground_truth_is_consistent(scenario):
    assert scenario.expected_alerts and set(scenario.expected_alerts) <= DEFINED_ALERTS
    for action in scenario.correct_actions + scenario.acceptable_actions:
        assert action.tool in ACTION_TOOLS
        assert action.service is None or action.service in TARGETS
    if scenario.cause is not Cause.NONE:
        assert scenario.root_cause_service in TARGETS


class FakeLab:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *args, **kwargs: self.calls.append((name, args, kwargs))


@pytest.mark.parametrize("scenario", SCENARIOS.values(), ids=lambda s: s.id)
def test_inject_only_touches_the_root_cause_or_a_false_alarm_target(scenario):
    lab = FakeLab()
    scenario.inject(lab)
    assert lab.calls, "inject did nothing"
    touched = {args[0] for _, args, _ in lab.calls}
    if scenario.root_cause_service:
        assert touched == {scenario.root_cause_service}


def test_config_scenarios_go_through_a_deploy():
    for sid in ("S03", "S04", "S08"):
        lab = FakeLab()
        SCENARIOS[sid].inject(lab)
        assert lab.calls[0][0] == "deploy"


def test_the_scenarios_need_a_real_mix_of_fixes():
    tools = [s.correct_actions[0].tool for s in EVAL_SCENARIOS]
    assert {t: tools.count(t) for t in ACTION_TOOLS} == {
        "restart_service": 3,
        "rollback_config": 5,
        "scale_service": 2,
        "none": 2,
    }


def test_a_restart_only_clears_what_a_restart_should_fix():
    """Runtime faults vanish with the process, so only a crash or a blip that ends by
    itself may use one. Everything else must survive a restart."""
    from injector.cases import ALL_CASES

    for case in {**ALL_CASES, **SCENARIOS}.values():
        lab = FakeLab()
        case.inject(lab)
        for name, _, spec in lab.calls:
            if name == "fault":
                assert spec.get("crash") or "duration_s" in spec or "log_line" in spec, case.id
        if any(name in ("deploy", "condition") for name, _, _ in lab.calls):
            touched = {args[0] for name, args, _ in lab.calls if name in ("deploy", "condition")}
            for action in case.correct_actions + case.acceptable_actions:
                assert action.tool != "restart_service" or action.service not in touched, case.id
