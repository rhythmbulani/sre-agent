"""The web console: the approval hand-off, a full run through the real Responder
(scripted model, fake Docker), and the protections of the local HTTP API."""

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from agent.approval import ApprovalRequest, PendingApprover
from agent.infra.prometheus import Series
from agent.llm.fake import ScriptedProvider
from agent.respond import Responder
from agent.verify import Verifier
from common.ports import DEFAULT_PORTS
from tests.unit.fakes import FakeDocker, FakeProm, make_ctx, status
from tests.unit.test_loop import diagnosis, done
from ui.__main__ import DEFAULT_PORT
from ui.monitor import Monitor
from ui.runner import Runner
from ui.server import create_app

HEADERS = {"X-SRE-UI": "1"}


def wait_until(check, timeout_s=5):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if value := check():
            return value
        time.sleep(0.01)
    raise AssertionError("timed out")


class FiringUntilFixed(FakeProm):
    """The payments error alert fires until the bad config is rolled back."""

    def __init__(self):
        super().__init__()
        self.store = None

    def alerts(self):
        if self.store and self.store.read("payments")["error_rate"] > 0:
            labels = {"alertname": "HighErrorRate", "service": "payments", "severity": "critical"}
            return [{"state": "firing", "labels": labels, "annotations": {"summary": "5xx"}}]
        return []


class FakeLab:
    def __init__(self, store):
        self.store = store
        self.clean = True

    def reset(self, wait=True):
        self.store.reset()
        return self.clean

    def deploy(self, service, patch, reason, author="ci"):
        self.store.deploy(service, patch, reason=reason, author=author)


@pytest.fixture
def world(tmp_path):
    prom = FiringUntilFixed()
    ctx = make_ctx(tmp_path, prom=prom, docker=FakeDocker({"payments": [status("payments")]}))
    prom.store = ctx.config
    ctx.settings.kill_file = tmp_path / "runs" / "KILL"
    ctx.settings.ollama_url = "http://127.0.0.1:1"  # nothing listens there
    ctx.settings.verify_poll_s = 0
    rollback = diagnosis(cause="bad_config", tool="rollback_config")

    def responder(llm, c, approver, summarize):
        # The fake HTTP client answers 200, so the smoke check passes.
        return Responder(
            llm, c, approver, verifier=Verifier(c, sleep=lambda _: None), summarize=summarize
        )

    runner = Runner(
        ctx.settings,
        lab=FakeLab(ctx.config),
        make_ctx=lambda s: ctx,
        make_llm=lambda s: ScriptedProvider([done(), rollback]),
        make_responder=responder,
    )
    client = TestClient(
        create_app(ctx.settings, runner, Monitor(ctx.settings, ctx)), base_url="http://localhost"
    )
    client.ctx, client.runner = ctx, runner
    yield client
    if pending := runner.approver.pending():  # let a blocked thread finish
        runner.approver.decide(pending["id"], False)


def start_and_wait_for_approval(client):
    assert client.post("/api/run", json={"scenario": "S04"}, headers=HEADERS).status_code == 202
    return wait_until(lambda: client.get("/api/run").json()["run"]["approval"])


def wait_for_end(client):
    def ended():
        run = client.get("/api/run").json()["run"]
        return run if run["ended_at"] else None

    return wait_until(ended)


# ---- approval hand-off ------------------------------------------------------


def request():
    return ApprovalRequest("inc", "rollback_config", {"service": "payments"}, "high", "s", "r")


def test_no_answer_means_rejected():
    decision = PendingApprover(timeout_s=0.01).approve(request())
    assert not decision.approved and decision.by == "no human available"


def test_only_the_open_request_can_be_approved():
    approver, out = PendingApprover(5), []
    assert not approver.decide("anything", True)  # nothing is waiting
    t = threading.Thread(target=lambda: out.append(approver.approve(request())))
    t.start()
    first = wait_until(approver.pending)["id"]
    assert not approver.decide("stale-id", True)
    assert approver.decide(first, False)
    assert not approver.decide(first, True)  # a second click can't flip the answer
    t.join(5)
    assert not out[0].approved and approver.pending() is None


# ---- a full run -------------------------------------------------------------


def test_inject_approve_recover(world):
    req = start_and_wait_for_approval(world)
    assert req["tool"] == "rollback_config" and req["risk"] == "high"
    assert world.ctx.config.read("payments")["error_rate"] == 0.4  # nothing ran yet
    # One run at a time.
    assert world.post("/api/run", json={"scenario": "S01"}, headers=HEADERS).status_code == 409
    assert world.post("/api/reset", headers=HEADERS).status_code == 409

    answer = {"id": req["id"], "approved": True}
    assert world.post("/api/approval", json=answer, headers=HEADERS).status_code == 200
    run = wait_for_end(world)
    assert run["status"] == "recovered" and run["error"] is None
    assert run["score"]["cause_ok"] and run["score"]["fix_ok"]
    assert "rollback_config" in run["report"]
    summary = next(e for e in run["events"] if e["kind"] == "summary")
    assert summary["resolution"] in run["report"]
    assert world.ctx.config.read("payments")["error_rate"] == 0.0
    kinds = [e["kind"] for e in run["events"]]
    assert kinds.index("approval") < kinds.index("action_start") < kinds.index("verify")

    past = world.get("/api/incidents").json()["incidents"]
    assert past[0]["status"] == "recovered" and past[0]["cause"] == "payments / bad_config"
    assert world.get(f"/api/incidents/{past[0]['id']}").json()["report"] == run["report"]


def test_reject_changes_nothing(world):
    req = start_and_wait_for_approval(world)
    world.post("/api/approval", json={"id": req["id"], "approved": False}, headers=HEADERS)
    assert wait_for_end(world)["status"] == "escalated"
    assert world.ctx.config.read("payments")["error_rate"] == 0.4


def test_kill_switch_beats_an_approval(world):
    req = start_and_wait_for_approval(world)
    on = world.post("/api/kill-switch", json={"on": True}, headers=HEADERS).json()
    assert "kill switch is on" in on["kill_switch"]
    world.post("/api/approval", json={"id": req["id"], "approved": True}, headers=HEADERS)
    run = wait_for_end(world)
    assert run["status"] == "escalated" and "kill switch" in run["events"][-1]["resolution"]
    assert world.ctx.config.read("payments")["error_rate"] == 0.4
    off = world.post("/api/kill-switch", json={"on": False}, headers=HEADERS).json()
    assert off["kill_switch"] is None


def test_a_failed_reset_stops_before_injecting(world):
    world.runner.lab.clean = False
    world.post("/api/run", json={"scenario": "S04"}, headers=HEADERS)
    run = wait_for_end(world)
    assert run["status"] == "failed" and run["incident_id"] is None
    assert world.ctx.config.read("payments")["error_rate"] == 0.0


def test_prompts_and_raw_data_stay_out_of_the_page(world):
    start_and_wait_for_approval(world)
    dumped = json.dumps(world.get("/api/run").json()["run"]["events"])
    assert '"messages"' not in dumped and '"raw"' not in dumped and '"data"' not in dumped


# ---- protections ------------------------------------------------------------


@pytest.mark.parametrize("path", ["/api/run", "/api/reset", "/api/approval", "/api/kill-switch"])
def test_posts_from_another_site_are_refused(world, path):
    body = {"scenario": "S04", "id": "x", "approved": True, "on": True}
    assert world.post(path, json=body).status_code == 403
    assert world.runner.run is None and not world.ctx.settings.kill_file.exists()


def test_foreign_host_header_is_refused(world):
    assert world.get("/api/state", headers={"Host": "evil.example"}).status_code == 400


def test_incident_id_cannot_read_other_files(world):
    for bad in ("..", "inc-20261222-000000", "..%2f..%2fconfig", "inc-20261222-000000%2f.."):
        assert world.get(f"/api/incidents/{bad}").status_code == 404
    assert world.runner.incident("../../config") is None


def test_unknown_scenario(world):
    resp = world.post("/api/run", json={"scenario": "S99"}, headers=HEADERS)
    assert resp.status_code == 404


def test_state_lists_services_and_survives_missing_ollama(world):
    state = world.get("/api/state").json()
    assert {s["name"] for s in state["services"]} >= {"gateway", "orders", "payments", "redis"}
    assert state["models"] is None and any("Ollama" in e for e in state["errors"])


def test_each_copy_of_a_scaled_service_gets_its_own_numbers(tmp_path):
    def cpu(name, value):
        return Series({"service": "inventory", "instance": f"{name}:8000"}, [(1.0, value)])

    first, extra = "sre-demo-inventory-1", "sre-demo-inventory-extra-1"
    prom = FakeProm(
        {"max by (instance, service) (rate(process_cpu": [cpu(first, 0.6), cpu(extra, 0.5)]}
    )
    copies = [status("inventory"), status("inventory", name=extra, extra_replica=True)]
    ctx = make_ctx(tmp_path, prom=prom, docker=FakeDocker({"inventory": copies}))
    ctx.settings.ollama_url = "http://127.0.0.1:1"
    services = {s["name"]: s for s in Monitor(ctx.settings, ctx).snapshot()["services"]}
    shown = {c["name"]: c["metrics"]["cpu"] for c in services["inventory"]["copies"]}
    assert shown == {first: [[1, 0.6]], extra: [[1, 0.5]]}
    assert services["orders"]["copies"] == []


def test_page_and_port(world):
    assert "SRE agent console" in world.get("/").text
    assert world.get("/static/app.js").status_code == 200
    assert DEFAULT_PORT not in DEFAULT_PORTS.values()
