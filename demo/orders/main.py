"""orders: creates an order by charging payments, then saving it to Postgres."""

import uuid

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field

from common import db
from common.app import create_app
from common.deps import reachable

client = httpx.Client()


def payments_url() -> str:
    return app.state.config.get()["payments_url"]


app = create_app(
    "orders",
    dependencies={
        "postgres": db.check,
        "payments": lambda: reachable(f"{payments_url()}/health")(),
    },
)
log = app.state.log
# The connection-leak fault (S07) opens real connections through the same code path.
app.state.conditions.open_db_connection = db.connect
app.state.conditions.close_db_connection = db.release


class OrderRequest(BaseModel):
    product_id: int
    qty: int = Field(gt=0)
    amount: float = Field(gt=0)


@app.post("/orders", status_code=201)
def create_order(req: OrderRequest) -> dict:
    ref = str(uuid.uuid4())
    url = f"{payments_url()}/charge"
    try:
        resp = client.post(url, json={"order_ref": ref, "amount": req.amount}, timeout=3.0)
    except httpx.HTTPError as exc:
        log.error(
            "payments call failed", extra={"error": f"{type(exc).__name__}: {exc}", "url": url}
        )
        raise HTTPException(502, "payments unavailable") from exc
    if resp.status_code >= 500:
        log.error("payments returned an error", extra={"upstream_status": resp.status_code})
        raise HTTPException(502, "payment failed")

    try:
        with db.connection() as conn:
            conn.execute(
                "INSERT INTO orders (ref, product_id, qty, amount, payment_id) "
                "VALUES (%s, %s, %s, %s, %s)",
                (ref, req.product_id, req.qty, req.amount, resp.json()["payment_id"]),
            )
    except Exception as exc:
        log.error("database error saving order", extra={"error": str(exc)})
        raise HTTPException(503, "database unavailable") from exc
    return {"order_ref": ref, "status": "created"}
