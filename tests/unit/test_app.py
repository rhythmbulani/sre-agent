"""The shared app factory and the services, tested in-process (no Docker)."""

import httpx
import pytest
from fastapi.testclient import TestClient

from common.app import create_app
from common.config import ConfigStore


@pytest.fixture
def app_and_store(tmp_path):
    store = ConfigStore(tmp_path)
    store.reset()
    app = create_app(
        "payments",
        fault_error_message="processor timeout",
        config_root=tmp_path,
        start_background=False,
    )
    app.state.config.min_interval_s = 0

    @app.get("/items/{item_id}")
    def item(item_id: int) -> dict:
        return {"id": item_id}

    return app, store


def metric_value(client: TestClient, name: str, **labels) -> float:
    for line in client.get("/metrics").text.splitlines():
        if line.startswith(name + "{") and all(f'{k}="{v}"' in line for k, v in labels.items()):
            return float(line.rsplit(" ", 1)[1])
    return 0.0


def test_requests_are_counted_by_route_template(app_and_store):
    client = TestClient(app_and_store[0])
    before = metric_value(client, "http_requests_total", route="/items/{item_id}", status="200")
    client.get("/items/1")
    client.get("/items/2")
    after = metric_value(client, "http_requests_total", route="/items/{item_id}", status="200")
    assert after - before == 2


def test_internal_routes_are_not_counted(app_and_store):
    client = TestClient(app_and_store[0])
    client.get("/health")
    assert metric_value(client, "http_requests_total", route="/health") == 0


def test_runtime_fault_makes_requests_fail_with_an_organic_message(app_and_store):
    client = TestClient(app_and_store[0])
    assert client.post("/admin/fault", json={"error_rate": 1.0}).status_code == 200
    resp = client.get("/items/1")
    assert resp.status_code == 500
    assert resp.json() == {"error": "processor timeout"}  # no "injected" giveaway
    client.delete("/admin/fault")
    assert client.get("/items/1").status_code == 200


def test_config_deploy_changes_behaviour_without_restart(app_and_store):
    app, store = app_and_store
    client = TestClient(app)
    store.deploy("payments", {"error_rate": 1.0}, reason="r", author="ci")
    assert client.get("/items/1").status_code == 500
    store.rollback("payments", reason="r", author="agent")
    assert client.get("/items/1").status_code == 200


def test_health_reports_dependencies(tmp_path):
    def broken():
        raise ConnectionError("nope")

    app = create_app(
        "orders", dependencies={"payments": broken}, config_root=tmp_path, start_background=False
    )
    resp = TestClient(app).get("/health")
    assert resp.status_code == 503
    assert resp.json()["dependencies"]["payments"].startswith("down")


def test_payments_charge():
    from payments.main import app

    resp = TestClient(app).post("/charge", json={"order_ref": "o1", "amount": 10})
    assert resp.status_code == 200 and resp.json()["status"] == "captured"


@pytest.mark.parametrize(
    ("exc", "status"),
    [(httpx.ReadTimeout("slow"), 504), (httpx.ConnectError("refused"), 502)],
)
def test_gateway_turns_downstream_failures_into_clear_errors(monkeypatch, exc, status):
    import gateway.main as gw

    def handler(request):
        raise exc

    monkeypatch.setattr(gw, "client", httpx.Client(transport=httpx.MockTransport(handler)))
    resp = TestClient(gw.app).get("/products")
    assert resp.status_code == status


def test_gateway_checkout_happy_path(monkeypatch):
    import gateway.main as gw

    def handler(request):
        if request.url.path == "/reserve":
            return httpx.Response(200, json={"unit_price": 7.5})
        return httpx.Response(201, json={"order_ref": "x", "status": "created"})

    monkeypatch.setattr(gw, "client", httpx.Client(transport=httpx.MockTransport(handler)))
    resp = TestClient(gw.app).post("/checkout", json={"product_id": 1, "qty": 2})
    assert resp.status_code == 200 and resp.json()["order"]["status"] == "created"
