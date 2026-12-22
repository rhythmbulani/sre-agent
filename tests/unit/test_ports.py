import re
from pathlib import Path

from agent.settings import Settings
from common.ports import DEFAULT_PORTS, host_port, host_url

COMPOSE = (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text()


def test_compose_publishes_the_same_default_host_ports():
    published = dict(re.findall(r"SRE_DEMO_(\w+)_PORT:-(\d+)\}", COMPOSE))
    assert {k.lower(): int(v) for k, v in published.items()} == DEFAULT_PORTS


def test_no_host_port_is_hardcoded_in_compose():
    assert not re.findall(r'ports: \["\d+:\d+"\]', COMPOSE)


def test_env_override_reaches_injector_and_agent(monkeypatch):
    monkeypatch.setenv("SRE_DEMO_GATEWAY_PORT", "28000")
    assert host_port("gateway") == 28000 and host_url("gateway") == "http://localhost:28000"
    import importlib

    import agent.settings as settings_module

    importlib.reload(settings_module)
    assert settings_module.Settings().gateway_url == "http://localhost:28000"
    monkeypatch.delenv("SRE_DEMO_GATEWAY_PORT")
    importlib.reload(settings_module)
    assert Settings is not None


def test_defaults_avoid_common_dev_ports():
    assert not set(DEFAULT_PORTS.values()) & {3000, 5000, 8000, 8080, 9090}
