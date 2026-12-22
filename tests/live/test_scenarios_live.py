"""Live tests: need `docker compose up -d` first. Run with:  pytest -m live -v

For each scenario: reset to clean, inject, wait for an expected alert, check the
container/alert evidence looks right, then reset again. Takes ~2 minutes per
scenario because Prometheus alert rules have `for:` windows.
"""

import pytest

from agent.settings import Settings
from agent.tools import ToolContext, parse_call
from agent.verify import Verifier
from injector.lab import SERVICE_URLS, Lab
from injector.scenarios import SCENARIOS

pytestmark = pytest.mark.live

ALERT_TIMEOUT_S = 180


@pytest.fixture(scope="module")
def lab():
    lab = Lab()
    try:
        lab.firing_alerts()
    except Exception:
        pytest.skip("stack not running: docker compose up -d")
    yield lab
    lab.reset(wait=True)


def test_stack_is_healthy_after_reset(lab):
    assert lab.reset(wait=True), "stack did not become clean after reset"
    for service in SERVICE_URLS:
        assert lab.healthy(service)
    assert (
        lab.http.post(
            f"{SERVICE_URLS['gateway']}/checkout", json={"product_id": 1, "qty": 1}
        ).status_code
        == 200
    )


def _firing(lab, scenario):
    return [a for a in lab.firing_alerts() if a["alertname"] in scenario.expected_alerts]


@pytest.mark.parametrize("sid", list(SCENARIOS), ids=str)
def test_scenario_fires_expected_alert_and_resets_clean(lab, sid):
    scenario = SCENARIOS[sid]
    assert lab.reset(wait=True), "could not start from a clean stack"
    scenario.inject(lab)
    fired = lab.wait_for(lambda: _firing(lab, scenario), timeout_s=ALERT_TIMEOUT_S)
    alerts = lab.firing_alerts()
    print(f"\n{sid} firing: {[(a['alertname'], a.get('service')) for a in alerts]}")
    assert fired, f"{sid}: none of {scenario.expected_alerts} fired; firing={alerts}"

    if sid == "S01":
        assert lab.container("orders").attrs["State"]["Status"] == "exited"
    if sid == "S02":
        assert lab.container("payments").status == "exited"
    if sid == "S09":
        assert lab.container("redis").status == "exited"

    assert lab.reset(wait=True), f"{sid}: stack did not return to clean after reset"


@pytest.mark.parametrize("sid", ["S03", "S05", "S06", "S07", "S10"])
def test_a_restart_does_not_fix_it_but_the_right_fix_does(lab, sid):
    scenario = SCENARIOS[sid]
    fix = scenario.correct_actions[0]
    assert lab.reset(wait=True)
    scenario.inject(lab)
    assert lab.wait_for(lambda: _firing(lab, scenario), timeout_s=ALERT_TIMEOUT_S)
    settings = Settings.from_env()

    def act(tool_name, timeout_s=settings.verify_timeout_s, **args):
        ctx = ToolContext.from_settings(settings.model_copy(update={"verify_timeout_s": timeout_s}))
        tool, parsed = parse_call(tool_name, {"service": fix.service, **args})
        out = tool(parsed, ctx)
        result = Verifier(ctx).verify(fix.service)
        print(f"\n{sid} {tool_name}: {out.summary} -> {result.line()}")
        return result

    assert not act("restart_service", timeout_s=100, reason="live test").recovered
    extra = {"replicas": 2} if fix.tool == "scale_service" else {}
    assert act(fix.tool, reason="live test", **extra).recovered
    assert lab.reset(wait=True)
