"""What the services look like right now: container state, metrics, alerts.

Read-only. Uses the agent's own Docker gateway and named metric queries, so the
page shows the same numbers the agent sees. Results are cached for a moment
because several browser tabs may poll at once.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from agent.detect import firing_alerts
from agent.infra.docker_gateway import READABLE_SERVICES
from agent.policy import Policy
from agent.settings import Settings
from agent.summarize.metrics import build_query
from agent.tools.base import ToolContext

METRICS = ("request_rate", "error_rate", "p95_latency", "cpu", "memory")
WINDOW_MIN = 10


class Monitor:
    def __init__(self, settings: Settings, ctx: ToolContext | None = None, ttl_s: float = 2.0):
        self.settings = settings
        self.ctx = ctx or ToolContext.from_settings(settings)
        self.policy = Policy(settings)
        self.ttl_s = ttl_s
        self._lock = threading.Lock()
        self._cached: dict | None = None
        self._cached_at = 0.0
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="monitor")

    def snapshot(self) -> dict:
        with self._lock:
            if self._cached is None or time.monotonic() - self._cached_at > self.ttl_s:
                self._cached = self._collect()
                self._cached_at = time.monotonic()
            return self._cached

    def _collect(self) -> dict:
        errors: list[str] = []

        def attempt(label: str, fn, default):
            try:
                return fn()
            except Exception as exc:  # show what is down instead of failing the page
                errors.append(f"{label}: {type(exc).__name__}: {str(exc)[:160]}")
                return default

        submit = self._pool.submit
        alerts = submit(
            attempt, "Prometheus", lambda: [a.__dict__ for a in firing_alerts(self.ctx.prom)], []
        )
        models = submit(attempt, "Ollama", self._models, None)
        metrics = {
            m: submit(attempt, "Prometheus", lambda m=m: self._metric(m), {}) for m in METRICS
        }
        status = {
            s: submit(attempt, "Docker", lambda s=s: self.ctx.docker.status(s), [])
            for s in READABLE_SERVICES
        }
        # Per-copy numbers only matter (and only cost queries) while something is scaled.
        copies: dict[str, dict[str, list]] = {}
        if any(len(f.result()) > 1 for f in status.values()):
            found = {
                m: submit(attempt, "Prometheus", lambda m=m: self._metric_per_copy(m), {})
                for m in METRICS
            }
            copies = {m: f.result() for m, f in found.items()}
        services = []
        for name in READABLE_SERVICES:
            containers = [c.__dict__ for c in status[name].result()]
            services.append(
                {
                    "name": name,
                    "containers": containers,
                    "up": bool(containers)
                    and all(
                        c["state"] == "running" and c["health"] in (None, "healthy")
                        for c in containers
                    ),
                    "metrics": {m: metrics[m].result().get(name, []) for m in METRICS},
                    "copies": [
                        {
                            "name": c["name"],
                            "metrics": {m: copies[m].get(c["name"], []) for m in METRICS},
                        }
                        for c in containers
                    ]
                    if len(containers) > 1
                    else [],
                    "cooldown_s": round(self.policy.cooldown_left(name)),
                }
            )
        return {
            "services": services,
            "alerts": alerts.result(),
            "models": models.result(),
            "model": self.settings.model,
            "kill_switch": self.policy.kill_reason(),
            "errors": sorted(set(errors)),
            "at": time.time(),
        }

    def _metric(self, name: str) -> dict[str, list]:
        series = self.ctx.prom.query_range(build_query(name, None), WINDOW_MIN)
        return {
            s.labels.get("service", "?"): [[round(t), round(v, 5)] for t, v in s.points]
            for s in series
        }

    def _metric_per_copy(self, name: str) -> dict[str, list]:
        series = self.ctx.prom.query_range(build_query(name, None, per_copy=True), WINDOW_MIN)
        return {  # the instance is "container-name:port"
            s.labels.get("instance", "?").split(":")[0]: [
                [round(t), round(v, 5)] for t, v in s.points
            ]
            for s in series
        }

    def _models(self) -> list[str]:
        resp = httpx.get(f"{self.settings.ollama_url}/api/tags", timeout=3)
        resp.raise_for_status()
        return [m["name"] for m in resp.json().get("models", [])]
