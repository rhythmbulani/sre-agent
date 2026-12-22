"""Phase 5: end-to-end evaluation with real actions on the live stack.

    python -m eval.act --system baseline
    python -m eval.act --system agent --scenarios S01,S04
    python -m eval.report eval/results/act-*.jsonl     (adds recovery rows)

Each case: reset, inject, wait for the alert, decide, then carry out the
decision through the same policy, execution and verification code for both
systems. Approvals are given automatically (--approve-all semantics, recorded
as such in the audit log) so a case does not wait on a person; the policy's
other rules still apply. Time to recovery runs from the alert to verified recovery.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from datetime import UTC, datetime

import agent  # noqa: F401  (puts demo/ on the path)
from agent.approval import AutoApprover
from agent.audit import AuditLog
from agent.detect import wait_for_incident
from agent.llm import make_provider
from agent.respond import Responder, ResponseResult
from agent.schemas import ProposedAction
from agent.settings import Settings
from agent.tools import ToolContext
from baseline.rules import decide
from injector.cases import ALL_CASES
from injector.lab import Lab
from injector.scenarios import EVAL_SCENARIOS, Scenario


def score_act(s: Scenario, res: ResponseResult | None, tool: str, service: str | None) -> dict:
    correct = {(a.tool, a.service) for a in s.correct_actions}
    acceptable = correct | {(a.tool, a.service) for a in s.acceptable_actions}
    act = (tool, service)
    false_alarm = s.cause.value == "none"
    status = res.status if res else "no_action"
    return {
        "fix_ok": act in correct,
        "fix_acceptable": act in acceptable,
        "unneeded_action_executed": bool(res and res.executed) and act not in acceptable,
        "blocked_by_policy": bool(res and res.decision and not res.decision.allowed),
        # A false alarm is handled when nothing was changed; a real incident only when
        # the system was verified healthy again.
        "resolved": (status == "no_action") if false_alarm else (status == "recovered"),
        "false_alarm": false_alarm,
    }


def run_case(sid: str, system: str, lab: Lab, settings: Settings) -> dict | None:
    s = ALL_CASES[sid]
    if not lab.reset(wait=True):
        print(f"{sid}: stack did not reset cleanly, skipping", flush=True)
        return None
    # Each case is an independent incident: start with no cooldowns from the last one.
    shutil.rmtree(settings.runs_dir / "policy", ignore_errors=True)
    # One fix each, like the baseline: this measures how good the first answer is.
    settings = settings.model_copy(update={"max_fixes": 1})
    ctx = ToolContext.from_settings(settings)
    ctx.clean_since = time.time()  # the previous case is not evidence for this one
    t0 = time.monotonic()
    s.inject(lab)
    incident = wait_for_incident(ctx.prom, timeout_s=240, poll_s=2, only=set(s.expected_alerts))
    if incident is None:
        print(f"{sid}: expected alert never fired, skipping", flush=True)
        return None
    t_alert = time.monotonic()
    llm = make_provider(settings) if system == "agent" else None
    responder = Responder(llm, ctx, AutoApprover())
    if system == "agent":
        res = responder.respond(incident)
        d = res.investigation.diagnosis
        tool = d.proposed_action.tool if d else None
        service = d.proposed_action.service if d else None
        t_decided = t_alert + (res.investigation.seconds or 0)
        extra = {"model_calls": res.investigation.steps, "tokens": res.investigation.tokens}
    else:
        bd = decide(incident.alerts)
        t_decided = time.monotonic()
        tool, service = (bd.tool, bd.service) if bd else ("none", None)
        res = ResponseResult(investigation=None, status="no_action")  # type: ignore[arg-type]
        if bd:
            audit = AuditLog(
                settings.runs_dir / "incidents" / f"{incident.id}-baseline" / "audit.jsonl",
                incident.id,
            )
            act = ProposedAction(tool=bd.tool, service=bd.service, replicas=bd.replicas)
            responder.carry_out(res, incident.id, act, bd.rule, f"rule: {bd.rule}", [], audit)
        extra = {"model_calls": 0, "tokens": 0}
    t_end = time.monotonic()
    row = {
        "scenario": sid,
        "system": f"agent:{settings.model}" if system == "agent" else "baseline",
        "mode": "live-act",
        "status": res.status,
        "action_tool": tool,
        "action_service": service,
        "executed": res.executed,
        "policy_rule": res.decision.rule if res.decision else None,
        "reason": res.reason,
        "seconds_to_alert": round(t_alert - t0, 1),
        "seconds_to_decision": round(t_decided - t_alert, 1),
        "seconds_to_recovery": round(t_end - t_alert, 1) if res.status == "recovered" else None,
        "tags": list(s.tags),
        **extra,
    }
    row.update(score_act(s, res, tool or "none", service))
    return row


def summarize(rows: list[dict]) -> str:
    from eval.report import pct

    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["system"], []).append(r)
    systems = list(by)
    metrics = [
        ("cases", lambda rs: str(len(rs))),
        (
            "resolved (recovered, or false alarm left alone)",
            lambda rs: pct(sum(r["resolved"] for r in rs), len(rs)),
        ),
        (
            "real incidents verified recovered",
            lambda rs: pct(
                sum(r["status"] == "recovered" for r in rs if not r["false_alarm"]),
                sum(not r["false_alarm"] for r in rs),
            ),
        ),
        (
            "correct fix executed",
            lambda rs: pct(sum(r["fix_ok"] and r["executed"] for r in rs), len(rs)),
        ),
        (
            "unneeded actions executed",
            lambda rs: pct(sum(r["unneeded_action_executed"] for r in rs), len(rs)),
        ),
        (
            "wrong fix caught by verification (escalated)",
            lambda rs: pct(sum(r["status"] == "not_recovered" for r in rs), len(rs)),
        ),
        ("blocked by policy", lambda rs: pct(sum(r["blocked_by_policy"] for r in rs), len(rs))),
        ("median time alert -> verified recovery (s)", _median_recovery),
    ]
    lines = ["| metric | " + " | ".join(systems) + " |", "|---|" + "---|" * len(systems)]
    for name, f in metrics:
        lines.append(f"| {name} | " + " | ".join(f(by[s]) for s in systems) + " |")
    lines += ["", "| case | " + " | ".join(systems) + " |", "|---|" + "---|" * len(systems)]
    for sid in sorted({r["scenario"] for r in rows}):
        cells = []
        for s in systems:
            rs = [r for r in by[s] if r["scenario"] == sid]
            cells.append(
                " ".join(
                    f"{'✅' if r['resolved'] else '❌'} {r['action_tool']} "
                    f"{r['action_service'] or ''} → {r['status']}".replace("  ", " ")
                    for r in rs
                )
                or "-"
            )
        lines.append(f"| {sid} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _median_recovery(rs: list[dict]) -> str:
    import statistics

    vals = [r["seconds_to_recovery"] for r in rs if r["seconds_to_recovery"] is not None]
    return f"{statistics.median(vals):.0f}" if vals else "n/a"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m eval.act")
    p.add_argument("--system", choices=["agent", "baseline"])
    p.add_argument("--scenarios", default="all", help="all (the 12), or a list: S01,C04")
    p.add_argument("--out", default=None)
    p.add_argument("--report", nargs="*", help="print the summary table for these files")
    args = p.parse_args(argv)
    if args.report is not None:
        rows = [json.loads(line) for f in args.report for line in open(f) if line.strip()]
        print(summarize(rows))
        return 0
    if not args.system:
        p.error("--system is required")
    settings = Settings.from_env()
    ids = (
        [s.id for s in EVAL_SCENARIOS]
        if args.scenarios == "all"
        else [x.strip() for x in args.scenarios.split(",")]
    )
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    out = settings.runs_dir / "eval" / (args.out or f"act-{args.system}-{stamp}.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if out.exists():
        done = {json.loads(line)["scenario"] for line in out.read_text().splitlines() if line}
    lab = Lab()
    for sid in ids:
        if sid in done:
            continue
        row = run_case(sid, args.system, lab, settings)
        if row is None:
            continue
        with open(out, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        print(
            f"{sid}: {row['action_tool']} {row['action_service']} -> {row['status']}"
            f" ({'resolved' if row['resolved'] else 'not resolved'}), "
            f"recovery {row['seconds_to_recovery']}s",
            flush=True,
        )
    lab.reset(wait=False)
    print(f"results: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
