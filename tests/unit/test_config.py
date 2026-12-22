import pytest

from common.config import DEFAULTS, ConfigStore, LiveConfig


@pytest.fixture
def store(tmp_path):
    s = ConfigStore(tmp_path)
    s.reset()
    return s


def test_missing_file_falls_back_to_defaults(tmp_path):
    assert ConfigStore(tmp_path / "empty").read("payments") == DEFAULTS["payments"]


def test_deploy_changes_config_and_logs_a_diff(store):
    entry = store.deploy("payments", {"error_rate": 0.4}, reason="new client", author="ci")
    assert store.read("payments")["error_rate"] == 0.4
    assert entry["diff"] == {"error_rate": {"from": 0.0, "to": 0.4}}
    assert [c["kind"] for c in store.changes()] == ["deploy"]


def test_rollback_restores_previous_version(store):
    store.deploy("payments", {"error_rate": 0.4}, reason="r1", author="ci")
    store.deploy("payments", {"extra_latency_ms": 900}, reason="r2", author="ci")
    store.rollback("payments", reason="fix", author="agent")
    cfg = store.read("payments")
    assert cfg["extra_latency_ms"] == 0 and cfg["error_rate"] == 0.4
    store.rollback("payments", reason="fix", author="agent")
    assert store.read("payments") == DEFAULTS["payments"]
    assert [c["kind"] for c in store.changes()] == ["deploy", "deploy", "rollback", "rollback"]


def test_rollback_without_history_raises(store):
    with pytest.raises(LookupError):
        store.rollback("orders", reason="x", author="agent")


def test_deploy_rejects_unknown_service(store):
    with pytest.raises(ValueError):
        store.deploy("postgres", {"x": 1}, reason="x", author="x")


def test_changes_can_be_filtered_by_time(store):
    store.deploy("orders", {"extra_latency_ms": 5}, reason="r", author="ci")
    assert store.changes(since_epoch=0)
    assert store.changes(since_epoch=10**12) == []


def test_reset_clears_history_and_changes(store):
    store.deploy("orders", {"extra_latency_ms": 5}, reason="r", author="ci")
    store.reset()
    assert store.history("orders") == [] and store.changes() == []
    assert store.read("orders") == DEFAULTS["orders"]


def test_live_config_picks_up_a_deploy(store, tmp_path):
    live = LiveConfig("payments", tmp_path, min_interval_s=0)
    assert live.get()["error_rate"] == 0.0
    store.deploy("payments", {"error_rate": 0.4}, reason="r", author="ci")
    assert live.get()["error_rate"] == 0.4


def test_live_config_keeps_last_good_value_if_file_is_broken(store, tmp_path):
    live = LiveConfig("payments", tmp_path, min_interval_s=0)
    (tmp_path / "payments.json").write_text("{not json")
    assert live.get() == DEFAULTS["payments"]


def test_config_files_are_world_readable(store, tmp_path):
    store.deploy("orders", {"extra_latency_ms": 1}, reason="r", author="ci")
    assert (tmp_path / "orders.json").stat().st_mode & 0o044 == 0o044


def test_conditions_are_not_config(store):
    store.set_condition("inventory", {"queue_ms": 3000})
    assert store.condition("inventory") == {"queue_ms": 3000}
    assert store.changes() == [] and store.read("inventory") == DEFAULTS["inventory"]
    with pytest.raises(LookupError):  # so a rollback can't remove load
        store.rollback("inventory", reason="x", author="agent")
    store.reset()
    assert store.condition("inventory") == {}
