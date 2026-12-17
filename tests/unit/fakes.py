"""In-memory stand-ins for Prometheus, Docker and HTTP so tools can be unit-tested."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import httpx

from agent.infra.docker_gateway import (
    ACTIONABLE_SERVICES,
    APP_SERVICES,
    READABLE_SERVICES,
    ContainerEvent,
    ContainerStatus,
    DockerGateway,
)
from agent.infra.prometheus import Series
from agent.settings import Settings
from agent.tools.base import ToolContext
from common.config import ConfigStore


class FakeProm:
    def __init__(self, series_by_metric: dict[str, list[Series]] | None = None):
        self.series_by_metric = series_by_metric or {}
        self.queries: list[str] = []

    def query_range(self, promql: str, minutes: int, step_s: int = 15) -> list[Series]:
        self.queries.append(promql)
        for needle, series in self.series_by_metric.items():
            if needle in promql:
                return series
        return []

    def alerts(self) -> list[dict]:
        return []


def status(service="orders", state="running", **kw) -> ContainerStatus:
    base = dict(
        name=f"sre-demo-{service}-1",
        service=service,
        state=state,
        health="healthy",
        exit_code=0,
        oom_killed=False,
        restart_count=0,
        started_at="2026-12-17T10:00:00.000000Z",
        finished_at="0001-01-01T00:00:00Z",
        extra_replica=False,
    )
    base.update(kw)
    return ContainerStatus(**base)


@dataclass
class FakeDocker:
    statuses: dict[str, list[ContainerStatus]] = field(default_factory=dict)
    log_lines: dict[str, list[str]] = field(default_factory=dict)
    event_list: list[ContainerEvent] = field(default_factory=list)
    calls: list[tuple] = field(default_factory=list)

    def status(self, service):
        DockerGateway.check_scope(service, READABLE_SERVICES)
        return self.statuses.get(service, [status(service)])

    def logs(self, service, since_s):
        DockerGateway.check_scope(service, READABLE_SERVICES)
        return self.log_lines.get(service, [])

    def events(self, since_s):
        return self.event_list

    def restart(self, service, timeout_s=5):
        DockerGateway.check_scope(service, ACTIONABLE_SERVICES)
        self.calls.append(("restart", service))
        self.statuses[service] = [status(service)]

    def scale(self, service, replicas):
        DockerGateway.check_scope(service, APP_SERVICES)
        self.calls.append(("scale", service, replicas))
        return replicas


def make_ctx(tmp_path, prom=None, docker=None, http_handler=None) -> ToolContext:
    settings = Settings(
        config_root=tmp_path / "config",
        runs_dir=tmp_path / "runs",
        prom_targets_dir=tmp_path / "targets",
    )
    store = ConfigStore(settings.config_root)
    store.reset()
    handler = http_handler or (lambda req: httpx.Response(200, json={}))
    return ToolContext(
        settings=settings,
        prom=prom or FakeProm(),
        docker=docker or FakeDocker(),
        config=store,
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def series(labels: dict, values: list[float], step: float = 15.0) -> Series:
    now = time.time()
    n = len(values)
    return Series(labels, [(now - (n - 1 - i) * step, v) for i, v in enumerate(values)])
