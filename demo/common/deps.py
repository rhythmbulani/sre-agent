"""Small helpers for calling other services."""

import httpx


def reachable(url: str, timeout_s: float = 1.0):
    """Dependency check: any HTTP answer counts as up. Only connection failures and
    timeouts count as down, so one sick service doesn't make every caller look sick."""

    def check() -> None:
        httpx.get(url, timeout=timeout_s)

    return check
