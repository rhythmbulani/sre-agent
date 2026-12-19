"""Detection: an incident starts when Prometheus has at least one alert firing."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

from agent.infra.prometheus import PrometheusClient
from agent.summarize.text import sanitize


@dataclass
class Alert:
    name: str
    service: str
    dependency: str | None
    severity: str
    summary: str
    active_at: float | None = None  # when the alert condition first became true

    def line(self) -> str:
        dep = f" dependency={self.dependency}" if self.dependency else ""
        return f"{self.name} ({self.severity}) service={self.service}{dep}: {self.summary}"


@dataclass
class Incident:
    id: str
    alerts: list[Alert]
    detected_at: float = field(default_factory=time.time)

    @property
    def started_at(self) -> float:
        """Earliest moment any of the alerts' conditions became true."""
        times = [a.active_at for a in self.alerts if a.active_at]
        return min(times) if times else self.detected_at


def firing_alerts(prom: PrometheusClient) -> list[Alert]:
    out = []
    for a in prom.alerts():
        if a.get("state") != "firing":
            continue
        labels, notes = a.get("labels", {}), a.get("annotations", {})
        out.append(
            Alert(
                name=labels.get("alertname", "?"),
                service=labels.get("service", "?"),
                dependency=labels.get("dependency"),
                severity=labels.get("severity", "warning"),
                summary=sanitize(notes.get("summary", ""), 120),
                active_at=_parse_time(a.get("activeAt")),
            )
        )
    return sorted(out, key=lambda a: (a.severity != "critical", a.name, a.service))


def _parse_time(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value[:26].rstrip("Z") + "+00:00").timestamp()
    except ValueError:
        return None


def new_incident_id() -> str:
    return "inc-" + datetime.now(UTC).strftime("%Y%m%d-%H%M%S")


def wait_for_incident(
    prom: PrometheusClient, timeout_s: float = 600, poll_s: float = 5, only: set[str] | None = None
) -> Incident | None:
    """Block until an alert fires (optionally only alerts named in `only`)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            alerts = firing_alerts(prom)
        except Exception:
            alerts = []
        if alerts and (only is None or any(a.name in only for a in alerts)):
            return Incident(new_incident_id(), alerts)
        time.sleep(poll_s)
    return None
