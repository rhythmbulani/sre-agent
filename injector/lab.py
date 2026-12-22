"""Handles to the running demo stack: services, containers, config and alerts.

The injector (and later the live tests) use this from the host machine, so all
addresses are the host-mapped ports from docker-compose.yml.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import docker
import httpx

from common.config import SERVICES, ConfigStore
from common.ports import host_url

PROJECT = "sre-demo"
REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_ROOT = Path(os.environ.get("SRE_DEMO_CONFIG", REPO_ROOT / "runs" / "config"))
SERVICE_URLS = {s: host_url(s) for s in ("gateway", "orders", "payments", "inventory")}
PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", host_url("prometheus"))
EXTRA_REPLICA_LABEL = "sre-demo.extra-replica"
PROM_TARGETS_DIR = REPO_ROOT / "runs" / "prom-targets"


class Lab:
    def __init__(self) -> None:
        self.http = httpx.Client(timeout=5.0)
        self.config = ConfigStore(CONFIG_ROOT)
        self._docker = None

    @property
    def docker(self) -> docker.DockerClient:
        if self._docker is None:
            self._docker = docker.from_env()
        return self._docker

    # ---- containers ----------------------------------------------------
    def container(self, service: str):
        found = self.docker.containers.list(
            all=True,
            filters={
                "label": [
                    f"com.docker.compose.project={PROJECT}",
                    f"com.docker.compose.service={service}",
                ]
            },
        )
        if not found:
            raise LookupError(f"no container for service {service!r}; is the stack up?")
        return next((c for c in found if EXTRA_REPLICA_LABEL not in c.labels), found[0])

    def stop(self, service: str) -> None:
        self.container(service).stop(timeout=2)

    def kill(self, service: str) -> None:
        self.container(service).kill()

    def project_containers(self) -> list:
        return self.docker.containers.list(
            all=True, filters={"label": f"com.docker.compose.project={PROJECT}"}
        )

    # ---- runtime faults -----------------------------------------------
    def fault(self, service: str, **spec: Any) -> None:
        resp = self.http.post(f"{SERVICE_URLS[service]}/admin/fault", json=spec)
        resp.raise_for_status()

    def clear_fault(self, service: str) -> bool:
        try:
            self.http.delete(f"{SERVICE_URLS[service]}/admin/fault").raise_for_status()
            return True
        except httpx.HTTPError:
            return False  # service is down; a restart clears its faults anyway

    def condition(self, service: str, **spec: Any) -> None:
        """Outside pressure (load, harmless noise). Unlike fault(), a restart keeps it."""
        self.config.set_condition(service, spec)

    # ---- config deploys -----------------------------------------------
    def deploy(
        self, service: str, patch: dict[str, Any], reason: str, author: str = "ci-pipeline"
    ) -> None:
        self.config.deploy(service, patch, reason=reason, author=author)

    # ---- observing -----------------------------------------------------
    def healthy(self, service: str) -> bool:
        try:
            return self.http.get(f"{SERVICE_URLS[service]}/health").status_code == 200
        except httpx.HTTPError:
            return False

    def firing_alerts(self) -> list[dict[str, str]]:
        """Alerts in state 'firing' as {alertname, service, ...labels}."""
        return [a["labels"] for a in self._alerts() if a["state"] == "firing"]

    def active_alerts(self) -> list[dict[str, str]]:
        """Firing or pending (condition true, `for:` window not yet elapsed)."""
        return [a["labels"] for a in self._alerts()]

    def _alerts(self) -> list[dict]:
        return self.http.get(f"{PROMETHEUS_URL}/api/v1/alerts").json()["data"]["alerts"]

    def wait_for(self, predicate, timeout_s: float, interval_s: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                if predicate():
                    return True
            except Exception:
                pass  # stack may be mid-restart
            time.sleep(interval_s)
        return False

    # ---- reset ---------------------------------------------------------
    def reset(self, wait: bool = True, timeout_s: float = 240.0) -> bool:
        """Undo every scenario: faults off, config back to defaults, everything running."""
        self.config.reset()
        for target_file in PROM_TARGETS_DIR.glob("*.json"):
            target_file.unlink()
        for c in self.project_containers():
            if EXTRA_REPLICA_LABEL in c.labels:
                c.remove(force=True)
            elif c.status != "running":
                c.start()
        for service in SERVICES:
            self.clear_fault(service)
        if not wait:
            return True
        clean = self.wait_for(
            lambda: all(self.healthy(s) for s in SERVICES) and not self.firing_alerts(),
            timeout_s=timeout_s,
            interval_s=5.0,
        )
        # Docker's event times are whole seconds: leave a gap, so that this cleanup does
        # not show up in the next incident's recent changes.
        time.sleep(2)
        return clean
