"""The web console's HTTP API and page. Local use only.

This server can approve production-style changes, so other websites open in the
same browser must not be able to reach it:
  * it listens on 127.0.0.1 only;
  * the Host header must be localhost (stops DNS rebinding);
  * every POST needs a custom header, which a cross-site page can't send
    without a CORS preflight that this server never grants (stops CSRF).
"""

from __future__ import annotations

from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from agent.settings import Settings
from common.ports import host_url
from ui.monitor import Monitor
from ui.runner import CASES, Busy, Runner

STATIC = Path(__file__).parent / "static"


class RunRequest(BaseModel):
    scenario: str | None = None
    model: str | None = None


class ApprovalAnswer(BaseModel):
    id: str
    approved: bool


class KillSwitch(BaseModel):
    on: bool


def same_page(x_sre_ui: str | None = Header(None)) -> None:
    if x_sre_ui != "1":
        raise HTTPException(403, "missing X-SRE-UI header")


def create_app(settings: Settings, runner: Runner, monitor: Monitor) -> FastAPI:
    app = FastAPI(title="SRE agent console", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
    write = [Depends(same_page)]

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/scenarios")
    def scenarios() -> dict:
        return {
            "scenarios": [{"id": s.id, "title": s.title, "tags": s.tags} for s in CASES.values()],
            "links": {n: host_url(n) for n in ("grafana", "prometheus")},
        }

    @app.get("/api/state")
    def state() -> dict:
        return monitor.snapshot()

    @app.get("/api/run")
    def run() -> dict:
        return {"run": runner.view()}

    @app.get("/api/incidents")
    def incidents() -> dict:
        return {"incidents": runner.history()}

    @app.get("/api/incidents/{incident_id}")
    def incident(incident_id: str) -> dict:
        found = runner.incident(incident_id)
        if found is None:
            raise HTTPException(404, "no such incident")
        return found

    @app.post("/api/run", dependencies=write, status_code=202)
    def start(body: RunRequest) -> dict:
        if body.scenario is not None and body.scenario not in CASES:
            raise HTTPException(404, f"unknown scenario {body.scenario}")
        return _launch(lambda: runner.start(body.scenario, body.model))

    @app.post("/api/reset", dependencies=write, status_code=202)
    def reset() -> dict:
        return _launch(runner.reset)

    @app.post("/api/approval", dependencies=write)
    def approval(body: ApprovalAnswer) -> dict:
        if not runner.approver.decide(body.id, body.approved):
            raise HTTPException(409, "that request is no longer waiting for an answer")
        return {"ok": True}

    @app.post("/api/kill-switch", dependencies=write)
    def kill_switch(body: KillSwitch) -> dict:
        path = Path(settings.kill_file)
        if body.on:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("set from the web console\n", encoding="utf-8")
        else:
            path.unlink(missing_ok=True)
        # Read back: SRE_AGENT_KILL in the environment can't be cleared from here.
        return {"kill_switch": monitor.policy.kill_reason()}

    def _launch(fn) -> dict:
        try:
            fn()
        except Busy as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
