"""Runs one incident at a time in a background thread, for the web UI.

    reset -> inject -> wait for the alert -> Responder (investigate, policy,
    approval, act, verify, report) -> score against the ground truth

It adds no new powers: the Responder, its policy engine and its verification are
the same objects the CLI uses. Progress is read back from the incident's audit
log, so the page can only show what was really recorded.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any

from agent.approval import PendingApprover
from agent.detect import wait_for_incident
from agent.llm import make_provider
from agent.respond import Responder, ResponseResult
from agent.settings import Settings
from agent.tools.base import ToolContext
from injector.cases import ALL_CASES
from injector.lab import Lab
from injector.scenarios import SCENARIOS, Scenario

CASES: dict[str, Scenario] = {**SCENARIOS, **ALL_CASES}
INCIDENT_ID = re.compile(r"^inc-\d{8}-\d{6}$")
# Prompts and raw tool data stay in audit.jsonl; the page needs only the story.
HIDDEN_FIELDS = {"messages", "raw", "data"}


class Busy(RuntimeError):
    """A run or a reset is already in progress."""


def read_events(path: Path) -> list[dict]:
    """The audit log without its bulky fields. Skips a line that is still being written."""
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        out.append({k: v for k, v in entry.items() if k not in HIDDEN_FIELDS})
    return out


def score(scenario: Scenario, res: ResponseResult) -> dict | None:
    """Compare the agent's top hypothesis and fix with what was really injected."""
    d = res.investigation.diagnosis
    if d is None:
        return None
    top, act = d.hypotheses[0], d.proposed_action
    good = {(a.tool, a.service) for a in scenario.correct_actions + scenario.acceptable_actions}
    return {
        "cause_ok": scenario.is_cause(top.service, top.cause.value),
        "fix_ok": (act.tool, act.service) in good,
        "causes": [f"{svc} / {cause}" for svc, cause in scenario.causes],
        "fixes": [f"{a.tool} {a.service or ''}".strip() for a in scenario.correct_actions],
    }


class Runner:
    def __init__(
        self,
        settings: Settings,
        lab: Any = None,
        make_ctx=ToolContext.from_settings,
        make_llm=make_provider,
        make_responder=Responder,
        approval_timeout_s: float = 600.0,
        alert_timeout_s: float = 240.0,
    ):
        self.settings = settings
        self.lab = lab or Lab()
        self.make_ctx = make_ctx
        self.make_llm = make_llm
        self.make_responder = make_responder
        self.approver = PendingApprover(approval_timeout_s)
        self.alert_timeout_s = alert_timeout_s
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.run: dict | None = None

    # ---- called by the web server --------------------------------------
    def start(self, scenario_id: str | None, model: str | None = None) -> None:
        """Inject a scenario and respond to it; None responds to what is already firing."""
        scenario = CASES[scenario_id] if scenario_id else None
        self._launch(
            {
                "kind": "incident",
                "scenario": {"id": scenario.id, "title": scenario.title} if scenario else None,
                "model": model or self.settings.model,
            },
            lambda run: self._incident(run, scenario),
        )

    def reset(self) -> None:
        self._launch({"kind": "reset"}, self._reset)

    def view(self) -> dict | None:
        run = self.run
        if run is None:
            return None
        events = read_events(self.audit_path(run["incident_id"])) if run["incident_id"] else []
        return {**run, "events": events, "approval": self.approver.pending(), "now": time.time()}

    def audit_path(self, incident_id: str) -> Path:
        return Path(self.settings.runs_dir) / "incidents" / incident_id / "audit.jsonl"

    def history(self, limit: int = 20) -> list[dict]:
        root = Path(self.settings.runs_dir) / "incidents"
        found = (
            [p.name for p in root.iterdir() if INCIDENT_ID.match(p.name)] if root.exists() else []
        )
        out = []
        for iid in sorted(found, reverse=True)[:limit]:
            events = read_events(self.audit_path(iid))
            end = next((e for e in reversed(events) if e["kind"] == "response_end"), None)
            decision = next((e for e in reversed(events) if e["kind"] == "decision"), None)
            top = decision["diagnosis"]["hypotheses"][0] if decision else None
            out.append(
                {
                    "id": iid,
                    "status": end["status"] if end else "read-only or unfinished",
                    "cause": f"{top['service']} / {top['cause']}" if top else None,
                }
            )
        return out

    def incident(self, incident_id: str) -> dict | None:
        """A past incident. The id is checked, so it can't be used to read other files."""
        if not INCIDENT_ID.match(incident_id) or not self.audit_path(incident_id).exists():
            return None
        report = self.audit_path(incident_id).with_name("report.md")
        return {
            "incident_id": incident_id,
            "events": read_events(self.audit_path(incident_id)),
            "report": report.read_text(encoding="utf-8") if report.exists() else None,
        }

    # ---- the background thread -----------------------------------------
    def _launch(self, info: dict, work) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise Busy("something is already running")
            run = {
                "phase": "starting",
                "phases": [],
                "started_at": time.time(),
                "ended_at": None,
                "incident_id": None,
                "status": None,
                "error": None,
                "score": None,
                "report": None,
                **info,
            }
            self.run = run
            self._thread = threading.Thread(
                target=self._guarded, args=(run, work), name="incident", daemon=True
            )
            self._thread.start()

    def _guarded(self, run: dict, work) -> None:
        try:
            work(run)
        except Exception as exc:
            run["status"] = "failed"
            run["error"] = f"{type(exc).__name__}: {exc}"[:400]
        run["ended_at"] = time.time()
        self._phase(run, "done")

    @staticmethod
    def _phase(run: dict, name: str) -> None:
        run["phase"] = name
        run["phases"] = [*run["phases"], {"name": name, "at": time.time()}]

    def _reset(self, run: dict) -> None:
        self._phase(run, "resetting")
        ok = self.lab.reset(wait=True)
        run["status"] = "clean" if ok else "failed"
        if not ok:
            run["error"] = "The services did not become healthy in time. Is the stack up?"

    def _incident(self, run: dict, scenario: Scenario | None) -> None:
        settings = self.settings.model_copy(update={"model": run["model"]})
        ctx = self.make_ctx(settings)
        if scenario:
            self._reset(run)
            if run["error"]:
                return
            run["status"] = None
            ctx.clean_since = time.time()
            self._phase(run, "injecting")
            scenario.inject(self.lab)
        self._phase(run, "waiting_for_alert")
        only = set(scenario.expected_alerts) if scenario else None
        incident = wait_for_incident(ctx.prom, self.alert_timeout_s, poll_s=2, only=only)
        if incident is None:
            run["status"], run["error"] = "failed", "No alert fired in time."
            return
        run["incident_id"] = incident.id
        self._phase(run, "responding")
        responder = self.make_responder(self.make_llm(settings), ctx, self.approver, summarize=True)
        res = responder.respond(incident)
        run["status"] = res.status
        run["seconds_to_recovery"] = res.seconds_to_recovery
        run["score"] = score(scenario, res) if scenario else None
        if res.report_path:
            run["report"] = Path(res.report_path).read_text(encoding="utf-8")
