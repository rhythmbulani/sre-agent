import logging
import random
import time

import pytest
from pydantic import ValidationError

from common.faults import FaultSpec, FaultState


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
