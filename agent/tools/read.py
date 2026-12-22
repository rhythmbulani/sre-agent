"""Read-only tools. They observe the system and return compact summaries."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Literal

from pydantic import Field

from agent.infra.docker_gateway import ContainerEvent
from agent.summarize.logs import summarize_logs
from agent.summarize.metrics import METRICS, build_query, summarize_series
from agent.summarize.text import sanitize
from agent.tools.base import (
    AppService,
    ReadTarget,
    Risk,
    Tool,
    ToolContext,
    ToolInput,
    ToolOutput,
)

MetricName = Literal[tuple(METRICS)]
# Metrics that only some services export. Asking for them on another service used to
# return "no data (service down...)", which the model read as "that service is down".
EXPORTED_BY = {
    "dependency_up": ("gateway", "orders", "inventory"),  # payments calls nothing
    "db_connections": ("orders", "inventory"),  # only these use Postgres
}  # type: ignore[valid-type]


def _ago(epoch: float, now: float | None = None) -> str:
    secs = max(0, (now or time.time()) - epoch)
    return f"{secs:.0f}s ago" if secs < 120 else f"{secs / 60:.0f}m ago"


def _iso_to_epoch(iso: str) -> float | None:
    if not iso or iso.startswith("0001"):
        return None
    return datetime.fromisoformat(iso[:26].rstrip("Z") + "+00:00").timestamp()


class QueryMetrics(Tool):
    name = "query_metrics"
    description = (
        "Summarize one named metric over the last N minutes, for one app service or all "
        "(omit service to compare services, e.g. db_connections to see who holds Postgres "
        "connections). Metrics: " + ", ".join(METRICS) + "."
    )
    risk = Risk.READ

    class Input(ToolInput):
        metric: MetricName
        service: AppService | None = Field(None, description="omit for all services")
        minutes: int = Field(10, ge=1, le=60)

    def run(self, args: Input, ctx: ToolContext) -> ToolOutput:
        exporters = EXPORTED_BY.get(args.metric)
        if args.service and exporters and args.service not in exporters:
            return ToolOutput(
                ok=True,
                summary=f"{args.service} does not export {args.metric} (only "
                f"{', '.join(exporters)} do). This says nothing about whether "
                f"{args.service} is up: use get_service_status.",
            )
        query = build_query(args.metric, args.service)
        minutes = ctx.clamp_minutes(args.minutes, minimum=1 if ctx.clean_since else 3)
        series = ctx.prom.query_range(query, minutes)
        if ctx.clean_since:  # whole minutes can reach slightly past the reset
            for s in series:
                s.points = [p for p in s.points if p[0] >= ctx.clean_since]
        lines = summarize_series(args.metric, series, minutes)
        return ToolOutput(
            ok=True, summary="\n".join(lines), data={"query": query, "series": len(series)}
        )


class SearchLogs(Tool):
    name = "search_logs"
    description = (
        "Count and de-duplicate a service's recent log lines at or above a level. "
        "Returns the top message patterns with counts, never raw logs."
    )
    risk = Risk.READ

    class Input(ToolInput):
        service: ReadTarget
        minutes: int = Field(5, ge=1, le=30)
        min_level: Literal["INFO", "WARNING", "ERROR"] = "WARNING"
        contains: str | None = Field(None, max_length=50, description="optional substring")

    def run(self, args: Input, ctx: ToolContext) -> ToolOutput:
        minutes = ctx.clamp_minutes(args.minutes)
        lines = ctx.docker.logs(args.service, since_s=ctx.since_s(minutes))
        summary = summarize_logs(args.service, lines, minutes, args.min_level, args.contains)
        note = ""
        if not summary.patterns and args.min_level == "ERROR":
            # "No errors" must not hide warnings: an overloaded service only logs warnings.
            warnings = summarize_logs(args.service, lines, minutes, "WARNING", args.contains)
            if warnings.patterns:
                summary, note = warnings, "\n  (no ERROR lines; these are the warnings)"
        return ToolOutput(
            ok=True,
            summary=summary.to_text(ctx.settings.max_tool_tokens - 15) + note,  # 15: the note
            data={
                "total_lines": summary.total_lines,
                "by_level": summary.by_level,
                "redacted_lines": summary.redacted_lines,
            },
        )


class GetServiceStatus(Tool):
    name = "get_service_status"
    description = (
        "Container state for a service (or all): running/exited, exit code, "
        "OOM kill, health, restarts, replicas."
    )
    risk = Risk.READ

    class Input(ToolInput):
        service: ReadTarget | None = Field(None, description="omit for all services")

    def run(self, args: Input, ctx: ToolContext) -> ToolOutput:
        services = [args.service] if args.service else list(ReadTarget.__args__)
        lines, data = [], {}
        for svc in services:
            statuses = ctx.docker.status(svc)
            data[svc] = [s.__dict__ for s in statuses]
            if not statuses:
                lines.append(f"{svc}: no container found")
                continue
            running = sum(s.state == "running" for s in statuses)
            for s in statuses:
                parts = [f"{svc} ({s.name}): {s.state}"]
                if s.health:
                    parts.append(s.health)
                if s.state != "running":
                    parts.append(f"exit code {s.exit_code}")
                    if s.oom_killed:
                        parts.append("OOMKilled")
                    ended = _iso_to_epoch(s.finished_at)
                    if ended:
                        parts.append(f"stopped {_ago(ended)}")
                else:
                    started = _iso_to_epoch(s.started_at)
                    if started:
                        parts.append(f"up since {_ago(started)}")
                if s.restart_count:
                    parts.append(f"{s.restart_count} restarts")
                lines.append(", ".join(parts))
            if len(statuses) > 1:
                lines.append(f"{svc}: {running}/{len(statuses)} replicas running")
        return ToolOutput(ok=True, summary="\n".join(lines), data=data)


class GetRecentChanges(Tool):
    name = "get_recent_changes"
    description = (
        "Config deploys/rollbacks and container lifecycle events "
        "(start, stop, die, oom) in the last N minutes."
    )
    risk = Risk.READ

    class Input(ToolInput):
        minutes: int = Field(30, ge=1, le=120)

    def run(self, args: Input, ctx: ToolContext) -> ToolOutput:
        now = time.time()
        since = max(now - args.minutes * 60, ctx.clean_since or 0)
        rows: list[tuple[float, str]] = []
        for c in ctx.config.changes(since_epoch=since):
            diff = "; ".join(f"{k} {v['from']!r}->{v['to']!r}" for k, v in c["diff"].items())
            rows.append(
                (
                    c["epoch"],
                    f"config {c['kind']} {c['service']}: {sanitize(diff, 120)}"
                    f" (reason: {sanitize(c['reason'], 80)}; by "
                    f"{sanitize(c['author'], 30)})",
                )
            )
        events = ctx.docker.events(since_s=ctx.since_s(args.minutes))
        for e in [*events, *self._from_state(ctx, events, since)]:
            exit_code = f" exit {e.exit_code}" if e.exit_code not in (None, "") else ""
            rows.append((e.time, f"container {e.action} {e.service}{exit_code}"))
        rows.sort()
        if not rows:
            return ToolOutput(
                ok=True,
                summary=f"no changes or container events in last {args.minutes}m",
                data={"count": 0},
            )
        lines = [f"{_ago(t, now)}: {text}" for t, text in rows]
        # Most recent last; if capped, keep the most recent events.
        lines = lines[-15:]
        return ToolOutput(ok=True, summary="\n".join(lines), data={"count": len(rows)})

    @staticmethod
    def _from_state(ctx: ToolContext, seen: list, since: float) -> list[ContainerEvent]:
        """Starts and exits read from the containers themselves. Docker only keeps its last
        256 events, and health checks fill that in about a minute, so older ones are gone."""
        known = {(e.service, e.action) for e in seen}
        out = []
        for service in ReadTarget.__args__:
            for c in ctx.docker.status(service):
                ended, started = _iso_to_epoch(c.finished_at), _iso_to_epoch(c.started_at)
                if ended and ended >= since and (service, "die") not in known:
                    out.append(ContainerEvent(ended, service, "die", str(c.exit_code)))
                if started and started >= since and (service, "start") not in known:
                    out.append(ContainerEvent(started, service, "start", None))
        return out


class RunSmokeCheck(Tool):
    name = "run_smoke_check"
    description = "End-to-end check through the gateway: list products, then a test checkout."
    risk = Risk.READ  # it does create one test order, which is harmless in this demo

    class Input(ToolInput):
        pass

    def run(self, args: Input, ctx: ToolContext) -> ToolOutput:
        base = ctx.settings.gateway_url
        steps = [
            ("products", "GET", "/products", None),
            ("checkout", "POST", "/checkout", {"product_id": 1, "qty": 1}),
        ]
        results, ok = [], True
        for label, method, path, body in steps:
            start = time.perf_counter()
            try:
                resp = ctx.http.request(method, f"{base}{path}", json=body)
                status = str(resp.status_code)
                passed = resp.status_code == 200
            except Exception as exc:
                status, passed = type(exc).__name__, False
            ms = (time.perf_counter() - start) * 1000
            ok &= passed
            results.append({"step": label, "status": status, "ms": round(ms), "passed": passed})
        detail = ", ".join(f"{r['step']} {r['status']} in {r['ms']}ms" for r in results)
        return ToolOutput(
            ok=True,
            summary=f"smoke check {'PASS' if ok else 'FAIL'}: {detail}",
            data={"passed": ok, "steps": results},
        )
