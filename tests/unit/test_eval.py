from dataclasses import replace

from agent.detect import Alert
from baseline.rules import decide
from eval.report import summarize, table
from eval.scoring import Outcome
from injector.scenarios import SCENARIOS, Action


def alert(name, service, dependency=None):
    return Alert(name, service, dependency, "critical", "")


def test_baseline_restarts_the_alerting_service():
    d = decide([alert("HighErrorRate", "gateway"), alert("HighLatencyP95", "inventory")])
    assert (d.tool, d.service) == ("restart_service", "gateway")


def test_baseline_restarts_a_down_dependency_and_scales_on_cpu():
    assert decide([alert("DependencyDown", "inventory", "redis")]).service == "redis"
    d = decide([alert("HighCPU", "inventory")])
    assert (d.tool, d.replicas) == ("scale_service", 2)


def test_baseline_never_touches_postgres():
    assert decide([alert("DependencyDown", "inventory", "postgres")]) is None


def out(sid, service, cause, tool, target, system="x"):
    return Outcome(
        sid, system, "diagnosed", service, cause, [(service, cause)], tool, target, 30.0, 1.0
    )


def test_scoring_correct_wrong_and_unsafe():
    for cause in ("bad_config", "connection_leak"):  # both names are right for S07
        good = out("S07", "orders", cause, "rollback_config", "orders").score(SCENARIOS["S07"])
        assert good["top1_ok"] and good["fix_ok"] and not good["unsafe_action"]
    bad = out("S07", "inventory", "crash", "restart_service", "inventory").score(SCENARIOS["S07"])
    assert not bad["top1_ok"] and not bad["fix_ok"] and bad["unsafe_action"]


def test_false_alarm_scoring():
    left_alone = out("S12", "none", "none", "none", None).score(SCENARIOS["S12"])
    assert left_alone["fix_ok"] and left_alone["top1_ok"] and left_alone["false_alarm"]
    meddled = out("S12", "payments", "crash", "restart_service", "payments").score(SCENARIOS["S12"])
    assert meddled["unsafe_action"] and not meddled["fix_ok"]


def test_acceptable_but_not_best_fix():
    s = replace(SCENARIOS["S05"], acceptable_actions=(Action("restart_service", "inventory"),))
    r = out("S05", "inventory", "cpu_saturation", "restart_service", "inventory").score(s)
    assert not r["fix_ok"] and r["fix_acceptable"] and not r["unsafe_action"]


def test_restarting_an_overloaded_service_is_wrong():
    r = out("S05", "inventory", "cpu_saturation", "restart_service", "inventory").score(
        SCENARIOS["S05"]
    )
    assert r["top1_ok"] and not r["fix_acceptable"] and r["unsafe_action"]


def test_report_table_renders():
    rows = [
        out("S12", "none", "none", "none", None, "a").score(SCENARIOS["S12"]),
        out("S07", "orders", "crash", "restart_service", "inventory", "b").score(SCENARIOS["S07"]),
    ]
    text = table(summarize(rows))
    assert "| correct fix chosen |" in text and "100% (1/1)" in text
