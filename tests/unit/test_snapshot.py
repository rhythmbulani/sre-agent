import time

import pytest

from agent.settings import Settings
from agent.tools import parse_call
from eval import snapshot

T = 1_700_000_000.0  # capture time


def snap():
    return {
        "case": "X",
        "captured_at": T,
        "detected_at": T - 5,
        "seconds_to_alert": 42.0,
        "alerts": [
            {
                "name": "ServiceDown",
                "service": "orders",
                "dependency": None,
                "severity": "critical",
                "summary": "orders down",
                "active_at": T - 60,
            }
        ],
        "prom": {
            snapshot.build_query("error_rate", None): [
                {"labels": {"service": "gateway"}, "points": [[T - 600, 0.0], [T - 30, 0.5]]}
            ]
        },
        "logs": {"orders": ['{"level": "ERROR", "msg": "boom", "ts": "2023-11-14T22:12:00"}']},
        "status": {
            "orders": [
                {
                    "name": "sre-demo-orders-1",
                    "service": "orders",
                    "state": "exited",
                    "health": None,
                    "exit_code": 1,
                    "oom_killed": False,
                    "restart_count": 0,
                    "started_at": "2023-11-14T22:00:00Z",
                    "finished_at": "2023-11-14T22:12:50Z",  # T - 30
                    "extra_replica": False,
                }
            ]
        },
        "events": [{"time": T - 30, "service": "orders", "action": "die", "exit_code": "1"}],
        "changes": [
            {
                "epoch": T - 7200 - 60,  # outside a 120-minute window
                "kind": "deploy",
                "service": "payments",
                "diff": {"error_rate": {"from": 0.0, "to": 0.4}},
                "reason": "old",
                "author": "x",
            }
        ],
        "smoke": [
            {"method": "GET", "path": "/products", "s": 0.0, "status_code": 200},
            {"method": "POST", "path": "/checkout", "s": 0.0, "error": "ReadTimeout"},
        ],
    }


def run(ctx, name, **args):
    tool, parsed = parse_call(name, args)
    return tool(parsed, ctx)


def test_replay_shifts_time_so_ages_read_as_at_capture():
    incident, ctx = snapshot.replay(snap(), Settings.from_env())
    assert abs(time.time() - incident.started_at - 60) < 2
    status = run(ctx, "get_service_status", service="orders").summary
    assert "exited" in status and "stopped 30s ago" in status
    changes = run(ctx, "get_recent_changes", minutes=120).summary
    assert "container die orders" in changes and "payments" not in changes


def test_replay_runs_the_real_summarizers():
    incident, ctx = snapshot.replay(snap(), Settings.from_env())
    ctx.not_before = incident.started_at - 180
    assert "gateway error_rate: now 50.0%" in run(ctx, "query_metrics", metric="error_rate").summary
    assert "no data" in run(ctx, "query_metrics", metric="error_rate", service="orders").summary
    assert "boom" in run(ctx, "search_logs", service="orders", min_level="ERROR").summary
    smoke = run(ctx, "run_smoke_check").summary
    assert "products 200" in smoke and "checkout ReadTimeout" in smoke


def test_replay_cannot_act():
    _, ctx = snapshot.replay(snap(), Settings.from_env())
    with pytest.raises(PermissionError):
        ctx.docker.restart("orders")
    with pytest.raises(PermissionError):
        ctx.config.rollback("orders")


def test_snapshot_round_trips_through_gzip(tmp_path):
    import gzip
    import json

    snapshot.snapshot_path("X", tmp_path).write_bytes(gzip.compress(json.dumps(snap()).encode()))
    assert snapshot.load("X", tmp_path)["seconds_to_alert"] == 42.0
