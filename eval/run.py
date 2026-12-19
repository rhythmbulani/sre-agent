"""Evaluation: run every scenario against the agent and/or the rule-based baseline.

    python -m eval.run --system baseline
    python -m eval.run --system agent --scenarios S01,S04 --runs 1
    python -m eval.report runs/eval/*.jsonl

Each run: reset to clean, inject, wait for an expected alert, decide, score, record.
Phase 3 is read-only: decisions are scored, not executed, so there is no
time-to-recovery yet (that comes with remediation in phase 4).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime

import agent  # noqa: F401  (puts demo/ on the path)
from agent.detect import wait_for_incident
from agent.llm import make_provider
from agent.loop import Investigator
from agent.settings import Settings
from agent.tools import ToolContext
from baseline.rules import decide
from eval.scoring import Outcome
from injector.lab import Lab
from injector.scenarios import EVAL_SCENARIOS, SCENARIOS


def run_one(sid: str, system: str, lab: Lab, settings: Settings) -> dict | None:
    scenario = SCENARIOS[sid]
    if not lab.reset(wait=True):
        print(f"{sid}: stack did not reset cleanly, skipping", flush=True)
        return None
    ctx = ToolContext.from_settings(settings)
    t0 = time.monotonic()
    scenario.inject(lab)
    incident = wait_for_incident(
        ctx.prom, timeout_s=240, poll_s=2, only=set(scenario.expected_alerts)
    )
    if incident is None:
        print(f"{sid}: expected alert never fired, skipping", flush=True)
        return None
    t_alert = time.monotonic()
    if system == "baseline":
        d = decide(incident.alerts)
        outcome = Outcome(
            sid,
            "baseline",
            "diagnosed" if d else "no_decision",
            d.service if d else None,
            d.cause if d else None,
            [(d.service, d.cause)] if d else [],
            d.tool if d else None,
            d.service if d else None,
            round(t_alert - t0, 1),
            round(time.monotonic() - t_alert, 3),
        )
    else:
        r = Investigator(make_provider(settings), ctx).investigate(incident)
        dg = r.diagnosis
        top = dg.hypotheses[0] if dg else None
        outcome = Outcome(
            sid,
            f"agent:{settings.model}",
            r.status,
            top.service if top else None,
            top.cause.value if top else None,
            [(h.service, h.cause.value) for h in dg.hypotheses] if dg else [],
            dg.proposed_action.tool if dg else None,
            dg.proposed_action.service if dg else None,
            round(t_alert - t0, 1),
            round(time.monotonic() - t_alert, 1),
            r.steps,
            r.tokens,
            r.invalid_outputs,
        )
    return outcome.score(scenario)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m eval.run")
    p.add_argument("--system", choices=["agent", "baseline"], required=True)
    p.add_argument("--scenarios", default="all", help="comma list, e.g. S01,S04")
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--out", default=None)
    args = p.parse_args(argv)
    settings = Settings.from_env()
    ids = (
        [s.id for s in EVAL_SCENARIOS]
        if args.scenarios == "all"
        else [x.strip().upper() for x in args.scenarios.split(",")]
    )
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    name = args.system if args.system == "baseline" else f"agent-{settings.model}"
    out = settings.runs_dir / "eval" / (args.out or f"{name.replace(':', '_')}-{stamp}.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    lab = Lab()
    for run in range(1, args.runs + 1):
        for sid in ids:
            row = run_one(sid, args.system, lab, settings)
            if row is None:
                continue
            row["run"] = run
            with open(out, "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
            print(
                f"{sid} run {run}: top1={row['top1_service']}/{row['top1_cause']} "
                f"{'OK' if row['top1_ok'] else 'wrong'}, fix={row['action_tool']} "
                f"{row['action_service']} {'OK' if row['fix_ok'] else 'wrong'}, "
                f"{row['seconds_to_diagnosis']}s",
                flush=True,
            )
    lab.reset(wait=False)
    print(f"results: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
