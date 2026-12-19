"""Evaluation: run every scenario against the agent and/or the rule-based baseline.

    python -m eval.run --system baseline
    python -m eval.run --system agent --scenarios S01,S04 --runs 1
    python -m eval.run --system agent --replay --scenarios all   # no Docker needed
    python -m eval.report runs/eval/*.jsonl

Live: reset to clean, inject, wait for an expected alert, decide, score, record.
Replay (--replay): the same, but the alert and every tool result come from a
recorded snapshot (eval/snapshot.py), so only the model runs. "all" means the
12 scenarios live and all 42 cases with --replay; "cases" is all 42 either way.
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
from injector.cases import ALL_CASES
from injector.lab import Lab
from injector.scenarios import EVAL_SCENARIOS

# The 42 replay cases split across three machines (Kaggle, Colab, the laptop). The
# laptop GPU is the slowest, so it gets a smaller share; interleaving keeps each
# share a similar mix of easy, compound and false-alarm cases.
_PATTERN = ["kaggle", "colab", "kaggle", "colab", "pc", "kaggle", "colab", "kaggle", "colab", "pc"]


def machine_split() -> dict[str, list[str]]:
    split: dict[str, list[str]] = {"kaggle": [], "colab": [], "pc": []}
    for i, cid in enumerate(ALL_CASES):
        split[_PATTERN[i % len(_PATTERN)]].append(cid)
    return split


def live_incident(sid: str, lab: Lab, settings: Settings):
    scenario = ALL_CASES[sid]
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
    return incident, ctx, round(time.monotonic() - t0, 1)


def replay_incident(sid: str, settings: Settings):
    from eval.snapshot import load, replay, snapshot_path

    if not snapshot_path(sid).exists():
        print(f"{sid}: no snapshot, skipping", flush=True)
        return None
    snap = load(sid)
    incident, ctx = replay(snap, settings)
    return incident, ctx, snap["seconds_to_alert"]


def run_one(sid: str, system: str, lab: Lab | None, settings: Settings) -> dict | None:
    scenario = ALL_CASES[sid]
    got = replay_incident(sid, settings) if lab is None else live_incident(sid, lab, settings)
    if got is None:
        return None
    incident, ctx, seconds_to_alert = got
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
            seconds_to_alert,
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
            seconds_to_alert,
            round(time.monotonic() - t_alert, 1),
            r.steps,
            r.tokens,
            r.invalid_outputs,
        )
    return outcome.score(scenario)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m eval.run")
    p.add_argument("--system", choices=["agent", "baseline"], required=True)
    p.add_argument(
        "--scenarios",
        default="all",
        help="all, cases, kaggle|colab|pc (a share), or a list: S01,C04",
    )
    p.add_argument("--replay", action="store_true", help="use recorded snapshots, no Docker")
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--out", default=None)
    args = p.parse_args(argv)
    settings = Settings.from_env()
    if args.scenarios in ("kaggle", "colab", "pc"):
        ids = machine_split()[args.scenarios]
    elif args.scenarios == "cases" or (args.scenarios == "all" and args.replay):
        ids = list(ALL_CASES)
    elif args.scenarios == "all":
        ids = [s.id for s in EVAL_SCENARIOS]
    else:
        ids = [x.strip() for x in args.scenarios.split(",") if x.strip()]
    unknown = [i for i in ids if i not in ALL_CASES]
    if unknown:
        p.error(f"unknown case ids: {', '.join(unknown)}")
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    name = args.system if args.system == "baseline" else f"agent-{settings.model}"
    out = settings.runs_dir / "eval" / (args.out or f"{name.replace(':', '_')}-{stamp}.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    # Re-running with the same --out resumes: (case, run) pairs already recorded are skipped.
    done = set()
    if out.exists():
        for line in out.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                done.add((r["scenario"], r.get("run", 1)))
    lab = None if args.replay else Lab()
    for run in range(1, args.runs + 1):
        for sid in ids:
            if (sid, run) in done:
                continue
            row = run_one(sid, args.system, lab, settings)
            if row is None:
                continue
            row["run"] = run
            row["mode"] = "replay" if args.replay else "live"
            with open(out, "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
            print(
                f"{sid} run {run}: top1={row['top1_service']}/{row['top1_cause']} "
                f"{'OK' if row['top1_ok'] else 'wrong'}, fix={row['action_tool']} "
                f"{row['action_service']} {'OK' if row['fix_ok'] else 'wrong'}, "
                f"{row['seconds_to_diagnosis']}s",
                flush=True,
            )
    if lab is not None:
        lab.reset(wait=False)
    print(f"results: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
