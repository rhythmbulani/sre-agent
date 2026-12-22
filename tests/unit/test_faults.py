import logging
import random
import time

import pytest
from pydantic import ValidationError

from common.config import DEFAULTS
from common.faults import FaultSpec, FaultState, conditions


def test_no_faults_by_default():
    f = FaultState()
    assert f.extra_latency_s() == 0
    assert not any(f.should_fail() for _ in range(1000))


def test_error_rate_is_roughly_respected():
    f = FaultState(rng=random.Random(42))
    f.set(FaultSpec(error_rate=0.3))
    failures = sum(f.should_fail() for _ in range(10_000))
    assert 2700 < failures < 3300


def test_config_error_rate_and_runtime_rate_take_the_max():
    f = FaultState(rng=random.Random(1))
    f.set(FaultSpec(error_rate=0.0))
    assert all(f.should_fail(config_error_rate=1.0) for _ in range(100))


def test_latency_adds_runtime_and_config():
    f = FaultState()
    f.set(FaultSpec(latency_ms=200))
    assert f.extra_latency_s(config_latency_ms=300) == pytest.approx(0.5)


def test_fault_expires_after_duration():
    f = FaultState()
    f.set(FaultSpec(latency_ms=500, duration_s=0.05))
    assert f.current().latency_ms == 500
    time.sleep(0.1)
    assert f.current().latency_ms == 0


def test_clear_releases_leaked_db_connections():
    closed = []
    f = FaultState()
    f.open_db_connection = lambda: object()
    f.close_db_connection = closed.append
    f.set(FaultSpec(leak_db_connections=True))
    time.sleep(0.5)
    f.clear()
    assert len(closed) >= 1


def test_log_line_is_written_once(caplog):
    f = FaultState()
    with caplog.at_level(logging.ERROR):
        f.set(FaultSpec(log_line="hello from the injector"))
    assert [r.getMessage() for r in caplog.records] == ["hello from the injector"]


@pytest.mark.parametrize("bad", [{"error_rate": 1.5}, {"latency_ms": -1}, {"duration_s": 0}])
def test_invalid_fault_specs_are_rejected(bad):
    with pytest.raises(ValidationError):
        FaultSpec(**bad)


# ---- conditions: what comes back after a restart ------------------------------


def test_a_healthy_config_has_no_conditions():
    for service, config in DEFAULTS.items():
        assert conditions(config, {}) == FaultSpec(), service


def test_bad_deploys_and_load_become_faults():
    assert conditions({"cache_max_items": 0}, {}).leak_mb_per_s > 0
    assert conditions({"db_close_idle": False}, {}).leak_db_connections
    both = conditions({"cache_max_items": 0}, {"queue_ms": 3000})
    assert both.queue_ms == 3000 and both.leak_max_mb > 0


def test_a_second_replica_drains_the_queue():
    f = FaultState()
    f.set(FaultSpec(queue_ms=3000))
    assert f.queue_s() == pytest.approx(3.0)
    f.replicas = 2
    assert f.queue_s() < 0.2


def test_the_cache_leak_stops_before_an_oom_kill_and_is_freed_on_clear():
    f = FaultState()
    f.set(FaultSpec(leak_mb_per_s=10, leak_max_mb=2))
    time.sleep(0.6)
    assert len(f._leaked) == 2  # 1 MB per step
    f.clear()
    assert f._leaked == []


def test_a_connection_leak_that_starts_before_the_service_is_ready_still_leaks():
    # After a restart the bad config is read before the service attaches its DB hook.
    state = FaultState()
    state.set(FaultSpec(leak_db_connections=True))
    time.sleep(0.05)
    state.open_db_connection = object
    deadline = time.monotonic() + 2
    while not state._leaked_conns and time.monotonic() < deadline:
        time.sleep(0.02)
    leaked = bool(state._leaked_conns)
    state.clear()
    assert leaked
