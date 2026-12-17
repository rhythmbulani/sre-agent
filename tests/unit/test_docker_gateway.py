"""Scope checks in the real DockerGateway happen before any Docker call."""

import json

import pytest

from agent.infra.docker_gateway import DockerGateway, ScopeError


class ExplodingClient:
    """Any attribute access means the gateway reached Docker; the tests forbid that."""

    def __getattr__(self, name):
        raise AssertionError(f"Docker was called ({name}) before the scope check")


@pytest.fixture
def gw(tmp_path):
    return DockerGateway("sre-demo", tmp_path / "targets", client=ExplodingClient())


@pytest.mark.parametrize(
    "call",
    [
        lambda g: g.restart("postgres"),
        lambda g: g.restart("prometheus"),
        lambda g: g.logs("grafana", 60),
        lambda g: g.status("loadgen"),
        lambda g: g.scale("redis", 2),
        lambda g: g.scale("postgres", 2),
    ],
)
def test_out_of_scope_services_are_refused(gw, call):
    with pytest.raises(ScopeError):
        call(gw)


@pytest.mark.parametrize("replicas", [0, 4, -1])
def test_replica_limits(gw, replicas):
    with pytest.raises(ValueError):
        gw.scale("orders", replicas)


def test_prometheus_targets_file_for_extra_replicas(gw, tmp_path):
    gw._write_prom_targets("inventory", ["sre-demo-inventory-extra-1"])
    data = json.loads((tmp_path / "targets" / "inventory.json").read_text())
    assert data == [
        {"targets": ["sre-demo-inventory-extra-1:8000"], "labels": {"service": "inventory"}}
    ]
    gw._write_prom_targets("inventory", [])
    assert json.loads((tmp_path / "targets" / "inventory.json").read_text()) == []


def test_targets_file_is_world_readable(gw, tmp_path):
    gw._write_prom_targets("orders", ["x"])
    assert (tmp_path / "targets" / "orders.json").stat().st_mode & 0o044 == 0o044
