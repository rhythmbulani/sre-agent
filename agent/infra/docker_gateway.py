"""The ONLY way the agent touches Docker.

Every method takes a service name, checks it against an allowlist, and only
looks at containers labelled as part of the demo Compose project. There is no
method that runs a command, removes volumes, or touches anything else. This is
a guardrail on its own, independent of the policy engine that comes later.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import docker
from docker.errors import DockerException

APP_SERVICES = ("gateway", "orders", "payments", "inventory")
ACTIONABLE_SERVICES = (*APP_SERVICES, "redis")  # may be restarted
READABLE_SERVICES = (*ACTIONABLE_SERVICES, "postgres")  # postgres: look, never touch
MAX_REPLICAS = 3
EXTRA_REPLICA_LABEL = "sre-demo.extra-replica"
INTERESTING_EVENTS = {"create", "start", "restart", "stop", "kill", "die", "oom", "destroy"}


class ScopeError(PermissionError):
    """Raised when asked to touch something outside the demo project."""


@dataclass
class ContainerStatus:
    name: str
    service: str
    state: str  # running / exited / restarting / ...
    health: str | None  # healthy / unhealthy / starting / None if no healthcheck
    exit_code: int
    oom_killed: bool
    restart_count: int
    started_at: str
    finished_at: str
    extra_replica: bool


@dataclass
class ContainerEvent:
    time: float
    service: str
    action: str
    exit_code: str | None


class DockerGateway:
    def __init__(
        self, project: str, prom_targets_dir: Path, client: docker.DockerClient | None = None
    ):
        self.project = project
        self.prom_targets_dir = Path(prom_targets_dir)
        self._client = client

    @property
    def client(self) -> docker.DockerClient:
        if self._client is None:
            self._client = docker.from_env()
        return self._client

    # ---- scope ---------------------------------------------------------
    @staticmethod
    def check_scope(service: str, allowed: tuple[str, ...] = ACTIONABLE_SERVICES) -> None:
        if service not in allowed:
            raise ScopeError(f"service {service!r} is outside the agent's scope")

    def containers(self, service: str, allowed: tuple[str, ...] = READABLE_SERVICES) -> list:
        """Base container first, then extra replicas."""
        self.check_scope(service, allowed)
        project = f"com.docker.compose.project={self.project}"
        base = self.client.containers.list(
            all=True, filters={"label": [project, f"com.docker.compose.service={service}"]}
        )
        extra = self.client.containers.list(
            all=True, filters={"label": [project, f"{EXTRA_REPLICA_LABEL}={service}"]}
        )
        return base + sorted(extra, key=lambda c: c.name)

    def _base(self, service: str):
        found = [c for c in self.containers(service) if EXTRA_REPLICA_LABEL not in c.labels]
        if not found:
            raise LookupError(f"no container for {service}; is the stack running?")
        return found[0]

    # ---- reading -------------------------------------------------------
    def status(self, service: str) -> list[ContainerStatus]:
        out = []
        for c in self.containers(service):
            c.reload()
            s = c.attrs["State"]
            out.append(
                ContainerStatus(
                    name=c.name,
                    service=service,
                    state=s["Status"],
                    health=(s.get("Health") or {}).get("Status"),
                    exit_code=s.get("ExitCode", 0),
                    oom_killed=bool(s.get("OOMKilled")),
                    restart_count=c.attrs.get("RestartCount", 0),
                    started_at=s.get("StartedAt", ""),
                    finished_at=s.get("FinishedAt", ""),
                    extra_replica=EXTRA_REPLICA_LABEL in c.labels,
                )
            )
        return out

    def logs(self, service: str, since_s: int) -> list[str]:
        since = int(time.time()) - since_s
        lines: list[str] = []
        for c in self.containers(service):
            raw = c.logs(since=since, stdout=True, stderr=True)
            lines.extend(raw.decode("utf-8", errors="replace").splitlines())
        return lines

    def events(self, since_s: int) -> list[ContainerEvent]:
        now = datetime.now(UTC)
        since = datetime.fromtimestamp(now.timestamp() - since_s, UTC)
        stream = self.client.events(
            since=since,
            until=now,
            decode=True,
            filters={"type": "container", "label": f"com.docker.compose.project={self.project}"},
        )
        out = []
        for e in stream:
            action = e.get("Action", "")
            if action not in INTERESTING_EVENTS:
                continue
            attrs = e.get("Actor", {}).get("Attributes", {})
            service = attrs.get("com.docker.compose.service") or attrs.get(EXTRA_REPLICA_LABEL, "?")
            out.append(ContainerEvent(e.get("time", 0), service, action, attrs.get("exitCode")))
        return out

    # ---- acting --------------------------------------------------------
    def restart(self, service: str, timeout_s: int = 5) -> None:
        for c in self.containers(service, allowed=ACTIONABLE_SERVICES):
            c.restart(timeout=timeout_s)

    def scale(self, service: str, replicas: int) -> int:
        """Set the number of running copies (1..MAX_REPLICAS). Returns the new count."""
        self.check_scope(service, allowed=APP_SERVICES)
        if not 1 <= replicas <= MAX_REPLICAS:
            raise ValueError(f"replicas must be between 1 and {MAX_REPLICAS}")
        extras = [
            c
            for c in self.containers(service, allowed=APP_SERVICES)
            if EXTRA_REPLICA_LABEL in c.labels
        ]
        wanted_extras = replicas - 1
        while len(extras) > wanted_extras:
            extras.pop().remove(force=True)
        while len(extras) < wanted_extras:
            extras.append(self._create_replica(service, index=len(extras) + 1))
        self._write_prom_targets(service, [c.name for c in extras])
        return 1 + len(extras)

    def _create_replica(self, service: str, index: int):
        """Clone the base container's image/env/limits; join the same network under the
        service's DNS name so callers spread across replicas (Docker DNS round-robin)."""
        base = self._base(service)
        api = self.client.api
        network = next(iter(base.attrs["NetworkSettings"]["Networks"]))
        hc = base.attrs["HostConfig"]
        name = f"{self.project}-{service}-extra-{index}"
        created = api.create_container(
            image=base.attrs["Config"]["Image"],
            name=name,
            environment=base.attrs["Config"]["Env"],
            labels={"com.docker.compose.project": self.project, EXTRA_REPLICA_LABEL: service},
            host_config=api.create_host_config(
                binds=hc.get("Binds") or [],
                mem_limit=hc.get("Memory") or None,
                nano_cpus=hc.get("NanoCpus") or None,
            ),
            networking_config=api.create_networking_config(
                {network: api.create_endpoint_config(aliases=[service])}
            ),
        )
        api.start(created["Id"])
        return self.client.containers.get(created["Id"])

    def _write_prom_targets(self, service: str, names: list[str]) -> None:
        self.prom_targets_dir.mkdir(parents=True, exist_ok=True)
        path = self.prom_targets_dir / f"{service}.json"
        groups = [{"targets": [f"{n}:8000" for n in names], "labels": {"service": service}}]
        fd, tmp = tempfile.mkstemp(dir=self.prom_targets_dir, prefix=".tmp-")
        with os.fdopen(fd, "w") as f:
            json.dump(groups if names else [], f)
        os.chmod(tmp, 0o644)  # mkstemp makes it owner-only; Prometheus runs as another user
        os.replace(tmp, path)


__all__ = [
    "DockerGateway",
    "ScopeError",
    "DockerException",
    "APP_SERVICES",
    "ACTIONABLE_SERVICES",
    "READABLE_SERVICES",
    "MAX_REPLICAS",
]
