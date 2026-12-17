"""Postgres access. One short-lived connection per request.

No connection pool on purpose: it keeps the code easy to follow and makes the
"connection exhaustion" scenario (S07) behave like it would with a leaky pool:
once Postgres hits max_connections, every service's next connect fails.
"""

from __future__ import annotations

import os
from contextlib import contextmanager

import psycopg
from prometheus_client import Gauge

DB_CONNECTIONS = Gauge("db_connections_open", "Postgres connections this process holds")

DSN = os.environ.get("DATABASE_URL", "postgresql://app:app@postgres:5432/shop")


def connect() -> psycopg.Connection:
    conn = psycopg.connect(DSN, connect_timeout=2, autocommit=True)
    DB_CONNECTIONS.inc()
    return conn


def release(conn: psycopg.Connection) -> None:
    conn.close()
    DB_CONNECTIONS.dec()


@contextmanager
def connection():
    conn = connect()
    try:
        yield conn
    finally:
        release(conn)


def check() -> None:
    with connection() as conn:
        conn.execute("SELECT 1")
