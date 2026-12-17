"""Versioned per-service configuration, the demo's stand-in for a deploy system.

Layout under the config root (mounted into every container at /config):

    <service>.json          current config for a service
    history/<service>.jsonl previous versions, newest last (used by rollback)
    changes.jsonl           change log: every deploy and rollback, with time and reason

Services only read. The failure injector "deploys" bad config with deploy(), and
the agent's rollback_config tool calls rollback(). Writes go to a temp file and
are renamed into place so a service never reads a half-written file.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SERVICES = ("gateway", "orders", "payments", "inventory")

DEFAULTS: dict[str, dict[str, Any]] = {
    "gateway": {
        "orders_url": "http://orders:8000",
        "inventory_url": "http://inventory:8000",
        "downstream_timeout_s": 2.0,
        "extra_latency_ms": 0,
        "error_rate": 0.0,
    },
    "orders": {
        "payments_url": "http://payments:8000",
        "extra_latency_ms": 0,
        "error_rate": 0.0,
    },
    "payments": {
        "extra_latency_ms": 0,
        "error_rate": 0.0,
    },
    "inventory": {
        "cache_ttl_s": 30,
        "extra_latency_ms": 0,
        "error_rate": 0.0,
    },
}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o644)  # mkstemp makes it owner-only; containers may run as another user
    os.replace(tmp, path)


class ConfigStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    # ---- reading -------------------------------------------------------
    def read(self, service: str) -> dict[str, Any]:
        """Current config: defaults overlaid with the file, if there is one."""
        merged = dict(DEFAULTS[service])
        path = self.root / f"{service}.json"
        if path.exists():
            merged.update(json.loads(path.read_text()))
        return merged

    def history(self, service: str) -> list[dict[str, Any]]:
        path = self.root / "history" / f"{service}.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def changes(self, since_epoch: float | None = None) -> list[dict[str, Any]]:
        path = self.root / "changes.jsonl"
        if not path.exists():
            return []
        out = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        if since_epoch is not None:
            out = [c for c in out if c["epoch"] >= since_epoch]
        return out

    # ---- writing -------------------------------------------------------
    def deploy(self, service: str, patch: dict[str, Any], reason: str, author: str) -> dict:
        """Apply a config change, keeping the old version for rollback."""
        if service not in SERVICES:
            raise ValueError(f"unknown service {service!r}")
        old = self.read(service)
        new = {**old, **patch}
        self._append(self.root / "history" / f"{service}.jsonl", old)
        _atomic_write(self.root / f"{service}.json", json.dumps(new, indent=2))
        return self._log_change(service, "deploy", old, new, reason, author)

    def rollback(self, service: str, reason: str, author: str) -> dict:
        """Restore the most recent previous version. Raises if there is none."""
        hist = self.history(service)
        if not hist:
            raise LookupError(f"no previous config version for {service}")
        current = self.read(service)
        previous = hist[-1]
        _atomic_write(self.root / f"{service}.json", json.dumps(previous, indent=2))
        hist_path = self.root / "history" / f"{service}.jsonl"
        _atomic_write(hist_path, "".join(json.dumps(h) + "\n" for h in hist[:-1]))
        return self._log_change(service, "rollback", current, previous, reason, author)

    def reset(self) -> None:
        """Back to defaults with empty history and change log (used by the injector)."""
        self.root.mkdir(parents=True, exist_ok=True)
        for service in SERVICES:
            _atomic_write(self.root / f"{service}.json", json.dumps(DEFAULTS[service], indent=2))
            (self.root / "history" / f"{service}.jsonl").unlink(missing_ok=True)
        (self.root / "changes.jsonl").unlink(missing_ok=True)

    def _log_change(self, service, kind, old, new, reason, author) -> dict:
        diff = {k: {"from": old.get(k), "to": new.get(k)} for k in new if old.get(k) != new.get(k)}
        entry = {
            "ts": _now(),
            "epoch": time.time(),
            "service": service,
            "kind": kind,
            "diff": diff,
            "reason": reason,
            "author": author,
        }
        self._append(self.root / "changes.jsonl", entry)
        return entry

    @staticmethod
    def _append(path: Path, obj: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps(obj) + "\n")


class LiveConfig:
    """What a service uses: re-reads its config file at most once a second."""

    def __init__(self, service: str, root: str | Path, min_interval_s: float = 1.0):
        self.service = service
        self.store = ConfigStore(root)
        self.min_interval_s = min_interval_s
        self._cached = self.store.read(service)
        self._checked_at = time.monotonic()

    def get(self) -> dict[str, Any]:
        now = time.monotonic()
        if now - self._checked_at >= self.min_interval_s:
            self._checked_at = now
            try:
                self._cached = self.store.read(self.service)
            except (OSError, ValueError):
                pass  # keep the last good config if the file is mid-write or broken
        return self._cached
