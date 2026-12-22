"""inventory: product catalogue and stock reservations.

Postgres is the source of truth. Redis is used two ways:
  * a read cache for GET /products (if Redis is down we fall back to Postgres)
  * a short per-product lock for POST /reserve (if Redis is down, reserve fails)
That split makes "Redis unavailable" (S09) a partial outage, which is realistic.
"""

import json
import os
import time

import redis
from fastapi import HTTPException
from pydantic import BaseModel, Field

from common import db
from common.app import create_app

REDIS_URL = os.environ.get("REDIS_URL", "redis://redis:6379/0")
cache = redis.Redis.from_url(REDIS_URL, socket_timeout=1, socket_connect_timeout=1)

app = create_app("inventory", dependencies={"postgres": db.check, "redis": cache.ping})
log = app.state.log
# Lets the connection-leak fault (S07 variants) open real connections here too.
app.state.conditions.open_db_connection = db.connect
app.state.conditions.close_db_connection = db.release


class ReserveRequest(BaseModel):
    product_id: int
    qty: int = Field(gt=0, le=10)


@app.get("/products")
def products() -> list[dict]:
    try:
        cached = cache.get("products")
        if cached:
            return json.loads(cached)
    except redis.RedisError as exc:
        log.warning("redis unavailable, serving products from database", extra={"error": str(exc)})
    try:
        with db.connection() as conn:
            rows = conn.execute(
                "SELECT id, name, price, stock FROM products ORDER BY id"
            ).fetchall()
    except Exception as exc:
        log.error("database error listing products", extra={"error": str(exc)})
        raise HTTPException(503, "database unavailable") from exc
    items = [{"id": r[0], "name": r[1], "price": float(r[2]), "stock": r[3]} for r in rows]
    try:
        ttl = int(app.state.config.get()["cache_ttl_s"])
        cache.set("products", json.dumps(items), ex=ttl)
    except redis.RedisError:
        pass  # already logged above if Redis is down
    return items


@app.post("/reserve")
def reserve(req: ReserveRequest) -> dict:
    lock_key = f"lock:product:{req.product_id}"
    try:
        deadline = time.monotonic() + 1.0
        while not cache.set(lock_key, "1", nx=True, ex=5):
            if time.monotonic() > deadline:
                raise HTTPException(409, "product is busy, retry")
            time.sleep(0.02)
    except redis.RedisError as exc:
        log.error("redis connection error while acquiring stock lock", extra={"error": str(exc)})
        raise HTTPException(503, "stock lock unavailable") from exc

    try:
        with db.connection() as conn:
            row = conn.execute(
                "UPDATE products SET stock = stock - %s WHERE id = %s AND stock >= %s "
                "RETURNING stock, price",
                (req.qty, req.product_id, req.qty),
            ).fetchone()
    except Exception as exc:
        log.error("database error reserving stock", extra={"error": str(exc)})
        raise HTTPException(503, "database unavailable") from exc
    finally:
        try:
            cache.delete(lock_key)
        except redis.RedisError:
            pass
    if row is None:
        raise HTTPException(409, "insufficient stock or unknown product")
    return {
        "product_id": req.product_id,
        "reserved": req.qty,
        "remaining": row[0],
        "unit_price": float(row[1]),
    }
