"""Fault flags: controllable failures inside a service.

Each service holds two sets, because what a restart can fix is the point of the demo:

  runtime     set over HTTP, lives in process memory, gone after a restart. Only used
              for a crash and for blips that end by themselves.
  conditions  follows the service's config and its conditions file, so it comes back
              after a restart. A leak that came with a deploy needs a rollback, and
              heavy load needs more replicas.

The injector sets the runtime ones through POST /admin/fault. In a real system /admin would
sit on an internal port; here it shares the app port to keep the demo small.
"""

from __future__ import annotations

import logging
import os
import random
import socket
import threading
import time
from collections.abc import Callable

from pydantic import BaseModel, Field

log = logging.getLogger("faults")


class FaultSpec(BaseModel):
    latency_ms: int = Field(0, ge=0, le=30_000, description="added to every request")
    error_rate: float = Field(0.0, ge=0.0, le=1.0, description="fraction of requests that fail")
    cpu_burn: bool = Field(False, description="busy-loop a background thread")
    leak_mb_per_s: float = Field(0.0, ge=0.0, le=100.0, description="allocate and keep memory")
    leak_max_mb: int = Field(0, ge=0, description="stop leaking here; 0 = until OOM-killed")
    load_cores: float = Field(0.0, ge=0.0, le=3.0, description="CPU work shared by all replicas")
    queue_ms: int = Field(0, ge=0, le=30_000, description="wait for a free worker, one replica")
    leak_db_connections: bool = Field(False, description="open DB connections and never close")
    noisy_logs: bool = Field(False, description="log scary but harmless ERROR lines")
    crash: bool = Field(False, description="exit the process")
    log_line: str | None = Field(None, description="write this exact line to the log once")
    duration_s: float | None = Field(None, gt=0, description="auto-clear after this long")


# What a bad deploy of these two settings does (used by S06 and S07).
UNBOUNDED_CACHE = {"leak_mb_per_s": 10.0, "leak_max_mb": 140}  # over the alert, below OOM
LEAKY_POOL = {"leak_db_connections": True}


def conditions(config: dict, pressure: dict) -> FaultSpec:
    """The faults that follow from a service's config plus the outside pressure on it."""
    spec = dict(pressure)
    if config.get("cache_max_items") == 0:  # 0 = no limit
        spec.update(UNBOUNDED_CACHE)
    if config.get("db_close_idle") is False:
        spec.update(LEAKY_POOL)
    return FaultSpec(**spec)


def count_replicas(service: str) -> int:
    """How many containers share this service's DNS name (scale_service adds them to it)."""
    try:
        return max(1, len(set(socket.gethostbyname_ex(service)[2])))
    except OSError:
        return 1


class FaultState:
    """Holds the active FaultSpec and runs the background fault workers."""

    def __init__(self, rng: random.Random | None = None):
        self.spec = FaultSpec()
        self.expires_at: float | None = None
        self.replicas = 1  # kept up to date by the service (see app.py)
        self.rng = rng or random.Random()
        self._lock = threading.Lock()
        self._generation = 0  # bumps on every change so old workers stop
        self._leaked: list[bytearray] = []
        # Set by the service that owns a DB (orders): opens one connection.
        self.open_db_connection: Callable[[], object] | None = None
        self.close_db_connection: Callable[[object], None] = lambda conn: conn.close()
        self._leaked_conns: list[object] = []

    # ---- control -------------------------------------------------------
    def set(self, spec: FaultSpec) -> None:
        with self._lock:
            self._generation += 1
            gen = self._generation
            self.spec = spec
            self.expires_at = time.monotonic() + spec.duration_s if spec.duration_s else None
        if spec.log_line:
            log.error(spec.log_line)
        if spec.crash:
            threading.Thread(target=self._crash, daemon=True).start()
        if spec.cpu_burn:
            threading.Thread(target=self._burn, args=(gen,), daemon=True).start()
        if spec.load_cores > 0:
            threading.Thread(target=self._load, args=(gen,), daemon=True).start()
        if spec.leak_mb_per_s > 0:
            threading.Thread(target=self._leak_memory, args=(gen,), daemon=True).start()
        if spec.leak_db_connections:
            threading.Thread(target=self._leak_conns, args=(gen,), daemon=True).start()
        if spec.noisy_logs:
            threading.Thread(target=self._noise, args=(gen,), daemon=True).start()

    def clear(self) -> None:
        self.set(FaultSpec())
        self._leaked.clear()
        for conn in self._leaked_conns:
            try:
                self.close_db_connection(conn)
            except Exception:
                pass
        self._leaked_conns.clear()

    def current(self) -> FaultSpec:
        if self.expires_at is not None and time.monotonic() >= self.expires_at:
            self.clear()
        return self.spec

    def _active(self, gen: int) -> bool:
        self.current()  # applies expiry
        return gen == self._generation

    # ---- per-request effects ------------------------------------------
    def extra_latency_s(self, config_latency_ms: int = 0) -> float:
        return (self.current().latency_ms + config_latency_ms) / 1000.0

    def queue_s(self) -> float:
        """Time a request waits for a free worker. Queues shrink much faster than load:
        halving the load per replica removes almost all of the wait."""
        return self.current().queue_ms / 1000.0 / self.replicas**4

    def should_fail(self, config_error_rate: float = 0.0) -> bool:
        rate = max(self.current().error_rate, config_error_rate)
        return rate > 0 and self.rng.random() < rate

    # ---- background workers -------------------------------------------
    def _crash(self) -> None:
        time.sleep(0.2)  # let the HTTP response go out first
        log.critical("fatal: unhandled exception in worker loop, shutting down")
        logging.shutdown()
        os._exit(1)

    def _burn(self, gen: int) -> None:
        while self._active(gen):
            sum(i * i for i in range(10_000))  # holds the GIL, starves request handling

    def _load(self, gen: int) -> None:
        while self._active(gen):
            share = min(1.0, self.spec.load_cores / self.replicas)
            busy_until = time.monotonic() + 0.05 * share
            while time.monotonic() < busy_until:
                sum(i * i for i in range(1_000))
            time.sleep(0.05 * (1 - share))

    def _leak_memory(self, gen: int) -> None:
        while self._active(gen):
            leaked_mb = len(self._leaked) * self.spec.leak_mb_per_s / 10
            if self.spec.leak_max_mb and leaked_mb >= self.spec.leak_max_mb:
                time.sleep(0.5)
                continue
            self._leaked.append(bytearray(int(self.spec.leak_mb_per_s * 1024 * 1024 / 10)))
            time.sleep(0.1)

    def _leak_conns(self, gen: int) -> None:
        while self._active(gen):
            if self.open_db_connection is None:  # the service is still starting up
                time.sleep(0.1)
                continue
            try:
                self._leaked_conns.append(self.open_db_connection())
            except Exception:
                time.sleep(2)  # database is full; keep holding what we have
            time.sleep(0.3)

    def _noise(self, gen: int) -> None:
        messages = [
            "TLS handshake used deprecated cipher suite, falling back",
            "idempotency key cache miss, recomputing",
            "slow GC pause detected (210ms)",
        ]
        while self._active(gen):
            log.error(self.rng.choice(messages))
            time.sleep(0.5)
