"""Builds a FastAPI app with everything the four services share.

Every service gets:
  * JSON request logs
  * /metrics  Prometheus metrics (requests, errors, latency, dependency health,
              plus process CPU and memory from prometheus_client's defaults)
  * /health   checks the service's own dependencies
  * /admin/fault  runtime fault flags (used only by the failure injector)
  * config-driven and runtime-driven latency / error injection on business routes
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections.abc import Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

from common.config import LiveConfig
from common.faults import FaultSpec, FaultState, conditions, count_replicas
from common.jsonlog import setup_logging

REQUESTS = Counter("http_requests_total", "HTTP requests", ["route", "method", "status"])
LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency",
    ["route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 10.0),
)
DEPENDENCY_UP = Gauge("dependency_up", "1 if a dependency answered its last check", ["dependency"])
LOG_MESSAGES = Counter("log_messages_total", "Log lines written, by level", ["level"])


class _CountingHandler(logging.Handler):
    """Counts log lines by level, so Prometheus can alert on an error-log spike."""

    def emit(self, record: logging.LogRecord) -> None:
        LOG_MESSAGES.labels(record.levelname).inc()


INTERNAL_PREFIXES = ("/metrics", "/health", "/admin")

DependencyCheck = Callable[[], None]  # raises if the dependency is unhealthy


def _route_path(app: FastAPI, request: Request) -> str:
    """Route template (e.g. /orders/{id}) so metrics don't get one label per URL."""
    from starlette.routing import Match

    for route in app.router.routes:
        match, _ = route.matches(request.scope)
        if match == Match.FULL:
            return getattr(route, "path", "unmatched")
    return "unmatched"


def create_app(
    service: str,
    dependencies: dict[str, DependencyCheck] | None = None,
    fault_error_message: str = "request handler failed",
    config_root: str | None = None,
    check_interval_s: float = 5.0,
    start_background: bool = True,
) -> FastAPI:
    log = setup_logging(service)
    logging.getLogger().addHandler(_CountingHandler())
    app = FastAPI(title=service)
    app.state.service = service
    app.state.log = log
    app.state.faults = FaultState()
    app.state.conditions = FaultState()  # follows config and load; back after a restart
    app.state.config = LiveConfig(service, config_root or os.environ.get("CONFIG_DIR", "/config"))
    app.state.dep_status = {}
    deps = dependencies or {}

    def check_dependencies() -> dict[str, str]:
        status = {}
        for name, check in deps.items():
            try:
                check()
                status[name] = "up"
                DEPENDENCY_UP.labels(name).set(1)
            except Exception as exc:  # any failure counts as down
                status[name] = f"down: {type(exc).__name__}"
                DEPENDENCY_UP.labels(name).set(0)
        app.state.dep_status = status
        return status

    def checker_loop() -> None:
        while True:
            check_dependencies()
            time.sleep(check_interval_s)

    def conditions_loop() -> None:
        store = app.state.config.store
        while True:
            try:
                wanted = conditions(store.read(service), store.condition(service))
            except (OSError, ValueError):
                wanted = app.state.conditions.spec  # file is mid-write: keep what we have
            if wanted != app.state.conditions.spec:
                app.state.conditions.clear()
                app.state.conditions.set(wanted)
            app.state.conditions.replicas = count_replicas(service)
            time.sleep(1.0)

    if start_background:
        threading.Thread(target=conditions_loop, daemon=True).start()
    if start_background and deps:
        threading.Thread(target=checker_loop, daemon=True).start()

    @app.middleware("http")
    async def observe(request: Request, call_next):
        path = request.url.path
        if path.startswith(INTERNAL_PREFIXES):
            return await call_next(request)

        start = time.perf_counter()
        cfg = app.state.config.get()
        faults: FaultState = app.state.faults
        delay = faults.extra_latency_s(int(cfg.get("extra_latency_ms", 0)))
        queued = app.state.conditions.queue_s()
        if queued >= 0.5:
            log.warning(f"all workers busy, request waited {queued * 1000:.0f}ms in the queue")
        delay += queued
        if delay:
            await request.body()  # read (and cache) the body so only a disconnect is left
            await asyncio.sleep(delay)

        if delay and await request.is_disconnected():
            # The caller gave up (e.g. gateway timeout) while we were slow. Record it
            # like nginx does, as 499, so it's visible as "caller timed out" evidence.
            response = JSONResponse({"error": "client closed request"}, status_code=499)
            log.warning("client closed request before response was sent", extra={"path": path})
        elif faults.should_fail(float(cfg.get("error_rate", 0.0))):
            response = JSONResponse({"error": fault_error_message}, status_code=500)
            log.error(fault_error_message, extra={"path": path, "status": 500})
        else:
            try:
                response = await call_next(request)
            except Exception:
                log.exception("unhandled error", extra={"path": path})
                response = JSONResponse({"error": "internal error"}, status_code=500)

        route_name = _route_path(app, request)
        elapsed = time.perf_counter() - start
        REQUESTS.labels(route_name, request.method, str(response.status_code)).inc()
        LATENCY.labels(route_name).observe(elapsed)
        level = logging.WARNING if response.status_code >= 500 else logging.INFO
        log.log(
            level,
            "request",
            extra={
                "method": request.method,
                "path": path,
                "status": response.status_code,
                "latency_ms": round(elapsed * 1000, 1),
            },
        )
        return response

    @app.get("/metrics")
    def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/health")
    def health() -> JSONResponse:
        status = check_dependencies()
        ok = all(v == "up" for v in status.values())
        return JSONResponse(
            {"service": service, "status": "ok" if ok else "degraded", "dependencies": status},
            status_code=200 if ok else 503,
        )

    @app.get("/admin/fault")
    def get_fault() -> FaultSpec:
        return app.state.faults.current()

    @app.post("/admin/fault")
    def set_fault(spec: FaultSpec) -> FaultSpec:
        app.state.faults.set(spec)
        return spec

    @app.delete("/admin/fault")
    def clear_fault() -> dict:
        app.state.faults.clear()
        return {"cleared": True}

    return app
