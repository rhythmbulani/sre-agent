"""gateway: the public API. Fans out to inventory and orders with a timeout."""

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field

from common.app import create_app
from common.deps import reachable

client = httpx.Client()


def cfg() -> dict:
    return app.state.config.get()


app = create_app(
    "gateway",
    dependencies={
        "orders": lambda: reachable(f"{cfg()['orders_url']}/health")(),
        "inventory": lambda: reachable(f"{cfg()['inventory_url']}/health")(),
    },
)
log = app.state.log


class CheckoutRequest(BaseModel):
    product_id: int
    qty: int = Field(1, gt=0, le=10)


def call(name: str, method: str, path: str, **kwargs) -> httpx.Response:
    """Call a downstream service, turning failures into clear 5xx answers + logs."""
    timeout = float(cfg()["downstream_timeout_s"])
    url = f"{cfg()[f'{name}_url']}{path}"
    try:
        resp = client.request(method, url, timeout=timeout, **kwargs)
    except httpx.TimeoutException as exc:
        log.error(
            f"upstream timeout calling {name}",
            extra={"upstream": name, "path": path, "timeout_s": timeout},
        )
        raise HTTPException(504, f"{name} timed out") from exc
    except httpx.HTTPError as exc:
        log.error(
            f"upstream unavailable: {name}",
            extra={"upstream": name, "path": path, "error": type(exc).__name__},
        )
        raise HTTPException(502, f"{name} unavailable") from exc
    if resp.status_code >= 500:
        log.error(
            f"upstream error from {name}",
            extra={"upstream": name, "path": path, "upstream_status": resp.status_code},
        )
        raise HTTPException(502, f"{name} failed")
    return resp


@app.get("/products")
def products() -> list[dict]:
    return call("inventory", "GET", "/products").json()


@app.post("/checkout")
def checkout(req: CheckoutRequest) -> dict:
    reservation = call(
        "inventory", "POST", "/reserve", json={"product_id": req.product_id, "qty": req.qty}
    )
    if reservation.status_code == 409:
        raise HTTPException(409, "out of stock")
    unit_price = reservation.json()["unit_price"]
    order = call(
        "orders",
        "POST",
        "/orders",
        json={
            "product_id": req.product_id,
            "qty": req.qty,
            "amount": round(unit_price * req.qty, 2),
        },
    )
    return {"status": "ok", "order": order.json()}
