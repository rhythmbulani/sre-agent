"""Thin Prometheus HTTP API client. Returns plain Python numbers, never raw JSON."""

from __future__ import annotations

import time
from dataclasses import dataclass

import httpx


class PrometheusError(RuntimeError):
    pass


@dataclass
class Series:
    labels: dict[str, str]
    points: list[tuple[float, float]]  # (unix time, value); NaN-free


class PrometheusClient:
    def __init__(self, base_url: str, timeout_s: float = 5.0, http: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/")
        self.http = http or httpx.Client(timeout=timeout_s)

    def _get(self, path: str, params: dict) -> dict:
        try:
            resp = self.http.get(f"{self.base_url}{path}", params=params)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise PrometheusError(f"prometheus unreachable: {type(exc).__name__}") from exc
        body = resp.json()
        if body.get("status") != "success":
            raise PrometheusError(body.get("error", "query failed"))
        return body["data"]

    def query_range(self, promql: str, minutes: int, step_s: int = 15) -> list[Series]:
        end = time.time()
        data = self._get(
            "/api/v1/query_range",
            {"query": promql, "start": end - minutes * 60, "end": end, "step": step_s},
        )
        out = []
        for r in data["result"]:
            points = [(float(t), float(v)) for t, v in r["values"] if v not in ("NaN", "+Inf")]
            out.append(Series(r["metric"], points))
        return out

    def alerts(self) -> list[dict]:
        """Active alerts (pending + firing) with labels, state and activeAt."""
        return self._get("/api/v1/alerts", {})["alerts"]
