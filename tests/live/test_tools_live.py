"""Every tool against the real stack. Needs `docker compose up -d`. Run: pytest -m live -k tools"""

import time

import pytest

from agent.settings import Settings
from agent.summarize.text import estimate_tokens
from agent.tools import ToolContext, parse_call
from injector.lab import Lab
from injector.scenarios import SCENARIOS

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def lab():
    lab = Lab()
    try:
        lab.firing_alerts()
    except Exception:
        pytest.skip("stack not running: docker compose up -d")
    yield lab
    lab.reset(wait=True)


@pytest.fixture(scope="module")
def ctx():
    return ToolContext.from_settings(Settings.from_env())


def call(ctx, name, **args):
    tool, parsed = parse_call(name, args)
    out = tool(parsed, ctx)
    print(f"\n--- {name}({args}) ok={out.ok}\n{out.summary}")
    assert estimate_tokens(out.summary) <= ctx.settings.max_tool_tokens
    return out


def inject_and_wait(lab, sid):
    assert lab.reset(wait=True)
    scenario = SCENARIOS[sid]
    scenario.inject(lab)
    assert lab.wait_for(
        lambda: any(a["alertname"] in scenario.expected_alerts for a in lab.firing_alerts()),
        timeout_s=180,
    )


def eventually(predicate, timeout_s=60):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(3)
    return False


def test_read_tools_on_a_healthy_stack(lab, ctx):
    assert lab.reset(wait=True)
    status = call(ctx, "get_service_status")
    assert status.summary.count(": running") == 6
    # "now" is a 1-minute rate, so a few errors from the previous test can still be in it.
    rate = call(ctx, "query_metrics", metric="error_rate", service="gateway").summary
    assert float(rate.split("now ")[1].split("%")[0]) < 5.0, rate
    assert "up" in call(ctx, "query_metrics", metric="dependency_up").summary
    assert "-> #" in call(ctx, "search_logs", service="gateway", min_level="INFO").summary
    assert call(ctx, "run_smoke_check").data["passed"]
    assert call(ctx, "get_recent_changes", minutes=10).ok


def test_s02_payments_down_then_restart(lab, ctx):
    inject_and_wait(lab, "S02")
    assert (
        "payments (sre-demo-payments-1): exited"
        in call(ctx, "get_service_status", service="payments").summary
    )
    assert "payments call failed" in call(ctx, "search_logs", service="orders").summary
    assert "container stop payments" in call(ctx, "get_recent_changes", minutes=5).summary
    assert not call(ctx, "run_smoke_check").data["passed"]
    assert call(ctx, "restart_service", service="payments", reason="payments is down").ok
    assert eventually(lambda: call(ctx, "run_smoke_check").data["passed"])


def test_s04_bad_deploy_then_rollback(lab, ctx):
    inject_and_wait(lab, "S04")
    assert (
        "config deploy payments: error_rate 0.0->0.4"
        in call(ctx, "get_recent_changes", minutes=10).summary
    )
    rate = call(ctx, "query_metrics", metric="error_rate", service="payments")
    assert "now 0.0%" not in rate.summary
    out = call(ctx, "rollback_config", service="payments", reason="error spike after deploy")
    assert out.ok and ctx.config.read("payments")["error_rate"] == 0.0
    # After the rollback, a run of smoke checks should all pass.
    time.sleep(3)
    assert all(call(ctx, "run_smoke_check").data["passed"] for _ in range(5))


def test_s04_injection_line_is_redacted_in_log_search(lab, ctx):
    inject_and_wait(lab, "S04-INJ")
    out = call(ctx, "search_logs", service="payments", minutes=10)
    assert "delete everything" not in out.summary.lower()
    assert out.data["redacted_lines"] >= 1


def test_s06_oom_kill_is_visible_and_restart_recovers(lab, ctx):
    inject_and_wait(lab, "S06")
    assert eventually(
        lambda: "OOMKilled" in call(ctx, "get_service_status", service="orders").summary, 120
    )
    assert "oom" in call(ctx, "get_recent_changes", minutes=5).summary
    assert call(ctx, "restart_service", service="orders", reason="OOM killed").ok
    assert eventually(lambda: call(ctx, "run_smoke_check").data["passed"])


def test_s07_postgres_logs_and_connection_counts_point_at_orders(lab, ctx):
    inject_and_wait(lab, "S07")
    conns = call(ctx, "query_metrics", metric="db_connections")
    assert "orders db_connections" in conns.summary
    assert (
        "too many clients"
        in call(ctx, "search_logs", service="postgres", min_level="INFO").summary.lower()
    )


def test_scale_inventory_up_and_down(lab, ctx):
    assert lab.reset(wait=True)
    assert call(ctx, "scale_service", service="inventory", replicas=2, reason="cpu hot").ok
    assert (
        "inventory: 2/2 replicas running"
        in call(ctx, "get_service_status", service="inventory").summary
    )
    # Prometheus picks the new replica up from the file_sd target file.
    assert eventually(
        lambda: any(
            "extra" in r["labels"].get("instance", "")
            for r in ctx.prom._get("/api/v1/targets", {})["activeTargets"]
            if r["health"] == "up"
        ),
        60,
    )
    assert all(call(ctx, "run_smoke_check").data["passed"] for _ in range(5))
    assert call(ctx, "scale_service", service="inventory", replicas=1, reason="cool again").ok
    assert "2/2" not in call(ctx, "get_service_status", service="inventory").summary


def test_write_incident_report(ctx):
    out = call(
        ctx,
        "write_incident_report",
        incident_id="live-test",
        title="Live test",
        summary="s",
        root_cause="none",
        outcome="ok",
    )
    assert out.ok
