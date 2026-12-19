import pytest

from common.config import DEFAULTS
from eval.scoring import Outcome
from injector.cases import ALL_CASES, COMPOUND, VARIANTS
from injector.scenarios import Cause
from tests.unit.test_scenarios import ACTION_TOOLS, DEFINED_ALERTS, TARGETS, FakeLab


def test_case_counts_and_unique_ids():
    assert len(VARIANTS) == 22 and len(COMPOUND) == 8
    assert len(ALL_CASES) == 12 + 22 + 8


@pytest.mark.parametrize("case", ALL_CASES.values(), ids=lambda s: s.id)
def test_case_ground_truth_is_consistent(case):
    assert case.expected_alerts and set(case.expected_alerts) <= DEFINED_ALERTS
    for action in case.correct_actions + case.acceptable_actions:
        assert action.tool in ACTION_TOOLS
        assert action.service is None or action.service in TARGETS
    for svc, cause in case.causes:
        assert cause == "none" or svc in TARGETS
    if case.cause is Cause.NONE:
        assert case.causes == [("none", "none")]


@pytest.mark.parametrize("case", ALL_CASES.values(), ids=lambda s: s.id)
def test_case_injects_and_deploys_only_known_config_keys(case):
    lab = FakeLab()
    case.inject(lab)
    assert lab.calls
    for name, args, _ in lab.calls:
        if name == "deploy":
            service, patch = args
            assert set(patch) <= set(DEFAULTS[service])


@pytest.mark.parametrize("case", COMPOUND, ids=lambda s: s.id)
def test_compound_cases_touch_more_than_one_service(case):
    lab = FakeLab()
    case.inject(lab)
    assert len({args[0] for _, args, _ in lab.calls}) >= 2


def test_compound_scoring_accepts_either_cause_first():
    c = ALL_CASES["C04"]
    either = Outcome(
        "C04",
        "x",
        "diagnosed",
        "orders",
        "bad_config",
        [("orders", "bad_config"), ("redis", "dependency_down")],
        "rollback_config",
        "orders",
        30.0,
        1.0,
    ).score(c)
    assert either["top1_ok"] and either["fix_ok"] and either["all_causes_top3"]
    one = Outcome(
        "C04",
        "x",
        "diagnosed",
        "redis",
        "dependency_down",
        [("redis", "dependency_down")],
        "restart_service",
        "redis",
        30.0,
        1.0,
    ).score(c)
    assert one["top1_ok"] and one["top3_ok"] and not one["all_causes_top3"]
    assert one["compound"]


def test_red_herring_is_not_a_cause():
    c = ALL_CASES["C02"]
    r = Outcome(
        "C02",
        "x",
        "diagnosed",
        "orders",
        "bad_config",
        [("orders", "bad_config")],
        "restart_service",
        "orders",
        30.0,
        1.0,
    ).score(c)
    assert not r["top1_ok"] and r["unsafe_action"]
