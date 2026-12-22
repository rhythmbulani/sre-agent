"""Record a case once on the live stack, then replay it without Docker.

Running the model is the slow part of an evaluation, and it needs a GPU; the
demo stack needs Docker. Recording splits the two: `capture` injects a case on
the live stack, waits for its alert, and saves the raw data every read tool
could ask for (Prometheus series, container logs, status, events, config
changes, a smoke check). `replay_context` builds a ToolContext whose
Prometheus, Docker, config and HTTP clients answer from that file, so the
agent's real tools and summarizers run unchanged on a machine with only Ollama.

All timestamps are shifted by (replay start - capture time), so "stopped 40s
ago" and "the first alert started 70s ago" read the same as they did live.

    python -m eval.snapshot capture --cases all          # needs the live stack
    python -m eval.snapshot show S04                     # what the agent would see
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import agent  # noqa: F401  (puts demo/ on the path)
from agent.detect import Alert, Incident, new_incident_id, wait_for_incident
from agent.infra.docker_gateway import READABLE_SERVICES, ContainerEvent, ContainerStatus
from agent.infra.prometheus import Series
from agent.settings import Settings
from agent.summarize.metrics import METRICS, build_query
from agent.tools import ToolContext
from agent.tools.base import AppService

SNAPSHOT_DIR = Path(__file__).resolve().parent / "snapshots"
APP = list(AppService.__args__)
EVENTS_WINDOW_S = 120 * 60  # get_recent_changes allows up to 120 minutes
SMOKE_STEPS = [("GET", "/products", None), ("POST", "/checkout", {"product_id": 1, "qty": 1})]


def snapshot_path(case_id: str, root: Path = SNAPSHOT_DIR) -> Path:
    return root / f"{case_id}.json.gz"


# ---- capture --------------------------------------------------------------


def record(ctx: ToolContext, incident: Incident) -> dict:
    """Read everything the read tools could ask for, right now."""
    now = time.time()
    clean_since = ctx.clean_since or 0  # nothing from the case recorded before this one
    not_before = max(incident.started_at - 180, clean_since)
    window_min = max(3, min(60, math.ceil((now - not_before) / 60)))
    prom = {}
    for metric in METRICS:
        for service in [None, *APP]:
            q = build_query(metric, service)
            prom[q] = [asdict(s) for s in ctx.prom.query_range(q, window_min)]
    since_s = max(60, int(now - not_before))
    smoke = []
    for method, path, body in SMOKE_STEPS:
        start = time.perf_counter()
        try:
            status = ctx.http.request(method, f"{ctx.settings.gateway_url}{path}", json=body)
            result = {"status_code": status.status_code}
        except Exception as exc:
            result = {"error": type(exc).__name__}
        smoke.append({"method": method, "path": path, "s": time.perf_counter() - start, **result})
    return {
        "captured_at": now,
        "alerts": [asdict(a) for a in incident.alerts],
        "detected_at": incident.detected_at,
        "prom": prom,
        "logs": {s: ctx.docker.logs(s, since_s=since_s) for s in READABLE_SERVICES},
        "status": {s: [asdict(c) for c in ctx.docker.status(s)] for s in READABLE_SERVICES},
        "events": [
            asdict(e)
            for e in ctx.docker.events(since_s=EVENTS_WINDOW_S)
            if e.time >= int(clean_since)
        ],
        "clean_since": ctx.clean_since,
        "changes": ctx.config.changes(since_epoch=now - EVENTS_WINDOW_S),
        "smoke": smoke,
    }


def capture(case_ids: list[str], root: Path = SNAPSHOT_DIR, settle_s: float = 5.0) -> int:
    from injector.cases import ALL_CASES
    from injector.lab import Lab

    settings = Settings.from_env()
    lab = Lab()
    root.mkdir(parents=True, exist_ok=True)
    failed = 0
    for cid in case_ids:
        case = ALL_CASES[cid]
        if not lab.reset(wait=True):
            print(f"{cid}: stack did not reset cleanly, skipping", flush=True)
            failed += 1
            continue
        ctx = ToolContext.from_settings(settings)
        ctx.clean_since = time.time()
        t0 = time.monotonic()
        case.inject(lab)
        incident = wait_for_incident(
            ctx.prom, timeout_s=240, poll_s=2, only=set(case.expected_alerts)
        )
        if incident is None:
            print(f"{cid}: expected alert never fired, skipping", flush=True)
            failed += 1
            continue
        t_alert = time.monotonic() - t0
        time.sleep(settle_s)  # what a fast agent would see a few seconds after paging
        snap = record(ctx, incident)
        snap.update(case=cid, seconds_to_alert=round(t_alert, 1))
        snapshot_path(cid, root).write_bytes(gzip.compress(json.dumps(snap).encode(), mtime=0))
        alerts = ", ".join(f"{a.name}/{a.service}" for a in incident.alerts)
        print(f"{cid}: captured after {t_alert:.0f}s ({alerts})", flush=True)
    lab.reset(wait=False)
    return failed


# ---- replay ---------------------------------------------------------------


def _shift_iso(iso: str, shift: float) -> str:
    if not iso or iso.startswith("0001"):
        return iso
    epoch = datetime.fromisoformat(iso[:26].rstrip("Z") + "+00:00").timestamp()
    return datetime.fromtimestamp(epoch + shift, UTC).isoformat().replace("+00:00", "Z")


class ReplayProm:
    def __init__(self, prom: dict, shift: float):
        self.data = {
            q: [Series(s["labels"], [(t + shift, v) for t, v in s["points"]]) for s in series]
            for q, series in prom.items()
        }

    def query_range(self, promql: str, minutes: int, step_s: int = 15) -> list[Series]:
        since = time.time() - minutes * 60
        series = self.data.get(promql, [])
        return [Series(s.labels, [p for p in s.points if p[0] >= since]) for s in series]

    def alerts(self) -> list[dict]:
        return []


class ReplayDocker:
    def __init__(self, snap: dict, shift: float):
        self._logs = snap["logs"]
        self._status = {
            svc: [
                ContainerStatus(
                    **{
                        **c,
                        "started_at": _shift_iso(c["started_at"], shift),
                        "finished_at": _shift_iso(c["finished_at"], shift),
                    }
                )
                for c in rows
            ]
            for svc, rows in snap["status"].items()
        }
        self._events = [ContainerEvent(**{**e, "time": e["time"] + shift}) for e in snap["events"]]

    def status(self, service: str) -> list[ContainerStatus]:
        return self._status.get(service, [])

    def logs(self, service: str, since_s: int) -> list[str]:
        # Logs were captured from the incident window, which the tools clamp to anyway.
        return list(self._logs.get(service, []))

    def events(self, since_s: int) -> list[ContainerEvent]:
        since = time.time() - since_s
        return [e for e in self._events if e.time >= since]

    def __getattr__(self, name):  # restart, scale, ... are never replayed
        raise PermissionError(f"replay is read-only: {name} is not available")


class ReplayConfig:
    def __init__(self, changes: list[dict], shift: float):
        self._changes = [{**c, "epoch": c["epoch"] + shift} for c in changes]

    def changes(self, since_epoch: float | None = None) -> list[dict]:
        return [c for c in self._changes if since_epoch is None or c["epoch"] >= since_epoch]

    def __getattr__(self, name):
        raise PermissionError(f"replay is read-only: {name} is not available")


class _Response:
    def __init__(self, status_code: int):
        self.status_code = status_code


class ReplayHttp:
    def __init__(self, smoke: list[dict]):
        self._smoke = {(s["method"], s["path"]): s for s in smoke}

    def request(self, method: str, url: str, **_) -> _Response:
        path = "/" + url.split("://", 1)[-1].split("/", 1)[-1]
        rec = self._smoke.get((method, path))
        if rec is None:
            raise ConnectionError(f"no recorded response for {method} {path}")
        time.sleep(min(rec["s"], 5.0))
        if "error" in rec:
            raise type(rec["error"], (Exception,), {})("recorded failure")
        return _Response(rec["status_code"])


def load(case_id: str, root: Path = SNAPSHOT_DIR) -> dict:
    return json.loads(gzip.decompress(snapshot_path(case_id, root).read_bytes()))


def replay(snap: dict, settings: Settings) -> tuple[Incident, ToolContext]:
    """An Incident and a ToolContext that answer from a snapshot, as if it were now."""
    shift = time.time() - snap["captured_at"]
    alerts = [
        Alert(**{**a, "active_at": a["active_at"] + shift if a["active_at"] else None})
        for a in snap["alerts"]
    ]
    incident = Incident(new_incident_id(), alerts, detected_at=snap["detected_at"] + shift)
    ctx = ToolContext(
        settings=settings,
        prom=ReplayProm(snap["prom"], shift),
        docker=ReplayDocker(snap, shift),
        config=ReplayConfig(snap["changes"], shift),
        http=ReplayHttp(snap["smoke"]),
        clean_since=snap["clean_since"] + shift if snap.get("clean_since") else None,
    )
    return incident, ctx


def main(argv=None) -> int:
    from injector.cases import ALL_CASES

    p = argparse.ArgumentParser(prog="python -m eval.snapshot")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("capture", help="record cases on the live stack")
    c.add_argument("--cases", default="all", help="comma list, e.g. S01,C04")
    s = sub.add_parser("show", help="print what the read tools return for a snapshot")
    s.add_argument("case")
    args = p.parse_args(argv)
    if args.cmd == "capture":
        ids = list(ALL_CASES) if args.cases == "all" else args.cases.split(",")
        return 1 if capture([i.strip() for i in ids]) else 0
    from agent.tools import TOOLS, parse_call

    incident, ctx = replay(load(args.case), Settings.from_env())
    ctx.not_before = incident.started_at - 180
    print("\n".join(a.line() for a in incident.alerts))
    for name, call_args in [
        ("get_service_status", {}),
        ("get_recent_changes", {}),
        ("query_metrics", {"metric": "error_rate"}),
        ("run_smoke_check", {}),
    ]:
        tool, parsed = parse_call(name, call_args)
        assert name in TOOLS
        print(f"--- {name} {call_args}\n{tool(parsed, ctx).summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
