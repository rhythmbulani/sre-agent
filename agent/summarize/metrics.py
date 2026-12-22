"""Named metric queries and their one-line summaries.

The model never writes PromQL: it picks a name from METRICS. That removes a
whole class of errors (invalid queries, huge result sets) and means every
query the agent can run is listed here and reviewable.
"""

from __future__ import annotations

from dataclasses import dataclass

from agent.infra.prometheus import Series


@dataclass(frozen=True)
class MetricDef:
    promql: str  # {sel} is replaced with a label selector for the service
    unit: str  # pct | s | cores | bytes | count | bool | rps
    group_by: tuple[str, ...] = ("service",)
    description: str = ""


METRICS: dict[str, MetricDef] = {
    "error_rate": MetricDef(
        # "or ... * 0": a service that never returned a 5xx has no 5xx series at all,
        # which would make the ratio "no data" instead of 0%.
        '(sum by (service) (rate(http_requests_total{{status=~"5..",{sel}}}[1m]))'
        " or sum by (service) (rate(http_requests_total{{{sel}}}[1m])) * 0)"
        " / sum by (service) (rate(http_requests_total{{{sel}}}[1m]))",
        "pct",
        description="fraction of requests answered with 5xx",
    ),
    "p95_latency": MetricDef(
        "histogram_quantile(0.95, sum by (service, le) "
        "(rate(http_request_duration_seconds_bucket{{{sel}}}[1m])))",
        "s",
        description="95th percentile request latency",
    ),
    "request_rate": MetricDef("sum by (service) (rate(http_requests_total{{{sel}}}[1m]))", "rps"),
    "status_codes": MetricDef(
        'sum by (service, status) (rate(http_requests_total{{status!~"2..",{sel}}}[1m]))',
        "rps",
        group_by=("service", "status"),
        description="non-2xx responses per second by status (499 = caller gave up)",
    ),
    "cpu": MetricDef(
        'max by (service) (rate(process_cpu_seconds_total{{job="services",{sel}}}[1m]))', "cores"
    ),
    "memory": MetricDef(
        'max by (service) (process_resident_memory_bytes{{job="services",{sel}}})', "bytes"
    ),
    "db_connections": MetricDef(
        "sum by (service) (db_connections_open{{{sel}}})",
        "count",
        description="Postgres connections held by the service",
    ),
    "dependency_up": MetricDef(
        "min by (service, dependency) (dependency_up{{{sel}}})",
        "bool",
        group_by=("service", "dependency"),
    ),
    "up": MetricDef('min by (service) (up{{job="services",{sel}}})', "bool"),
}


def build_query(metric: str, service: str | None, per_copy: bool = False) -> str:
    """`per_copy` splits a service into its replicas (used by the web UI)."""
    sel = f'service="{service}"' if service else 'service=~".+"'
    query = METRICS[metric].promql.format(sel=sel)
    return query.replace("by (service", "by (instance, service") if per_copy else query


def fmt(value: float, unit: str) -> str:
    if unit == "pct":
        return f"{value * 100:.1f}%"
    if unit == "s":
        return f"{value * 1000:.0f}ms" if value < 1 else f"{value:.2f}s"
    if unit == "bytes":
        return f"{value / 1e6:.0f}MB"
    if unit == "bool":
        return "up" if value >= 1 else "DOWN"
    if unit == "cores":
        return f"{value:.2f} cores"
    if unit == "rps":
        return f"{value:.2f}/s"
    return f"{value:.0f}"


def _changed_ago(points: list[tuple[float, float]], now: float) -> str | None:
    """When did the series move away from where the window started? (rough)"""
    start = points[0][1]
    for t, v in points:
        moved = abs(v - start) > max(0.5 * abs(start), 1e-3) and abs(v - start) > 0.02
        if moved:
            return f"{(now - t) / 60:.0f}m ago"
    return None


def summarize_series(metric: str, series: list[Series], minutes: int) -> list[str]:
    d = METRICS[metric]
    if not series:
        return [f"{metric}: no data in last {minutes}m (service down, idle, or not scraped)"]
    lines = []
    for s in sorted(series, key=lambda s: tuple(s.labels.get(k, "") for k in d.group_by)):
        name = " ".join(s.labels.get(k, "?") for k in d.group_by)
        if not s.points:
            lines.append(f"{name} {metric}: no data")
            continue
        values = [v for _, v in s.points]
        now_t, now_v = s.points[-1]
        line = (
            f"{name} {metric}: now {fmt(now_v, d.unit)}, {minutes}m ago "
            f"{fmt(values[0], d.unit)}, peak {fmt(max(values), d.unit)}"
        )
        if d.unit != "bool":
            changed = _changed_ago(s.points, now_t)
            line += f", changed {changed}" if changed else ", steady"
        elif min(values) < 1:
            line += f", DOWN for {sum(v < 1 for v in values)} of {len(values)} samples"
        lines.append(line)
    return lines
