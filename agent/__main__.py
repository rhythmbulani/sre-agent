"""SRE agent CLI.

python -m agent check                 # is Ollama up and the model pulled?
python -m agent investigate           # wait for an alert, then diagnose it
python -m agent scenario S03          # reset, inject S03, diagnose, score vs ground truth
python -m agent respond               # wait for an alert, diagnose, then act safely
python -m agent scenario S04 --act    # same as scenario, then act (asks you to approve)

Acting goes through the policy engine: restarts run automatically (with a
cooldown); scaling and config rollbacks wait for you to type "yes". Create
runs/KILL or set SRE_AGENT_KILL=1 to stop every action immediately.
"""

from __future__ import annotations

import argparse
import sys
import time

import httpx

from agent.detect import wait_for_incident
from agent.llm import make_provider
from agent.loop import InvestigationResult, Investigator
from agent.settings import Settings
from agent.tools import ToolContext


def print_result(r: InvestigationResult, act: bool = False) -> None:
    print(f"\n=== {r.incident.id}: {r.status} ===")
    for a in r.incident.alerts:
        print(f"  alert: {a.line()}")
    print("timeline:")
    for line in r.timeline:
        print(f"  {line}")
    if r.diagnosis:
        d = r.diagnosis
        print(f"summary: {d.summary}")
        for h in d.hypotheses:
            print(f"  #{h.rank} {h.service} / {h.cause.value}  ({h.confidence:.0%})")
            for e in h.evidence:
                print(f"      [{e.observation}] {e.fact}")
        a = d.proposed_action
        print(
            f"proposed action: {a.tool} {a.service or ''} {a.replicas or ''}".rstrip()
            + ("" if act else "   (not executed: read-only mode)")
        )
    else:
        print(f"escalated: {r.escalation_reason}")
    print(
        f"cost: {r.steps} model calls, {r.tokens} tokens, {r.seconds:.0f}s, "
        f"{r.invalid_outputs} invalid outputs"
    )
    if not act:
        print(f"report: {r.report_path}")


def print_response(res) -> None:
    print(f"\n=== response: {res.status} ===")
    for a in res.earlier:
        print(f"first fix: {a.action}: {a.verify.line()}")
    if res.action:
        print(f"action: {res.action}")
    if res.decision:
        print(f"policy: {res.decision.rule}: {res.decision.reason}")
    if res.approval:
        print(
            f"approval: {'approved' if res.approval.approved else 'rejected'} "
            f"by {res.approval.by} {res.approval.note}".rstrip()
        )
    if res.executed:
        print(f"executed: {res.action_output}")
    if res.verify:
        print(f"verify: {res.verify.line()}")
    if res.reason:
        print(f"reason: {res.reason}")
    if res.seconds_to_recovery is not None:
        print(f"time to recovery: {res.seconds_to_recovery:.0f}s")
    if res.summary:
        print(f"\nissue:    {res.summary.issue}")
        print(f"cause:    {res.summary.cause}")
        print(f"solution: {res.summary.resolution}\n")
    print(f"report: {res.report_path}")


def make_approver(approve_all: bool):
    from agent.approval import AutoApprover, CLIApprover

    return AutoApprover() if approve_all else CLIApprover()


def handle(settings: Settings, ctx: ToolContext, incident, act: bool, approve_all: bool):
    """Investigate, and with act=True respond. Returns (diagnosis or None, response or None)."""
    if not act:
        result = Investigator(make_provider(settings), ctx).investigate(incident)
        print_result(result)
        return result, None
    from agent.respond import Responder

    res = Responder(
        make_provider(settings), ctx, make_approver(approve_all), summarize=True
    ).respond(incident)
    print_result(res.investigation, act=True)
    print_response(res)
    return res.investigation, res


def cmd_check(settings: Settings) -> int:
    try:
        tags = httpx.get(f"{settings.ollama_url}/api/tags", timeout=5).json()
    except httpx.HTTPError as exc:
        print(f"Ollama not reachable at {settings.ollama_url}: {exc}")
        return 1
    names = [m["name"] for m in tags.get("models", [])]
    if not any(n == settings.model or n.startswith(settings.model + ":") for n in names):
        print(f"model {settings.model} not pulled. Run: ollama pull {settings.model}")
        print(f"available: {', '.join(names) or 'none'}")
        return 1
    print(f"ok: {settings.model} available at {settings.ollama_url}")
    return 0


def cmd_investigate(settings: Settings, timeout: float, act=False, approve_all=False) -> int:
    ctx = ToolContext.from_settings(settings)
    print("waiting for a firing alert ...")
    incident = wait_for_incident(ctx.prom, timeout_s=timeout)
    if incident is None:
        print("no alert fired")
        return 1
    _, res = handle(settings, ctx, incident, act, approve_all)
    return 0 if res is None or res.status in ("recovered", "no_action") else 2


def cmd_scenario(settings: Settings, sid: str, keep: bool, act=False, approve_all=False) -> int:
    from injector.cases import ALL_CASES
    from injector.lab import Lab
    from injector.scenarios import SCENARIOS

    scenario = {**ALL_CASES, **SCENARIOS}[sid]
    lab = Lab()
    print(f"resetting, then injecting {scenario.id}: {scenario.title}")
    if not lab.reset(wait=True):
        print("stack did not reset cleanly")
        return 1
    ctx = ToolContext.from_settings(settings)
    ctx.clean_since = time.time()
    scenario.inject(lab)
    incident = wait_for_incident(ctx.prom, timeout_s=240, only=set(scenario.expected_alerts))
    if incident is None:
        print("expected alert never fired")
        return 1
    result, res = handle(settings, ctx, incident, act, approve_all)
    if result.diagnosis:
        top = result.diagnosis.hypotheses[0]
        expected = scenario.root_cause_service or "none"
        ok = scenario.is_cause(top.service, top.cause.value)
        in_top3 = any(
            scenario.is_cause(h.service, h.cause.value) for h in result.diagnosis.hypotheses
        )
        print(
            f"ground truth: {expected} / {scenario.cause.value} -> top-1 "
            f"{'CORRECT' if ok else 'WRONG'}, top-3 {'yes' if in_top3 else 'no'}"
        )
    if not keep:
        lab.reset(wait=False)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agent")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    inv = sub.add_parser("investigate")
    inv.add_argument("--timeout", type=float, default=600)
    rsp = sub.add_parser("respond", help="investigate the next alert, then act safely")
    rsp.add_argument("--timeout", type=float, default=600)
    sc = sub.add_parser("scenario")
    sc.add_argument("id")
    sc.add_argument("--keep", action="store_true", help="leave the fault in place afterwards")
    sc.add_argument("--act", action="store_true", help="act on the diagnosis (phase 4)")
    for p in (rsp, sc):
        p.add_argument(
            "--approve-all",
            action="store_true",
            help="approve medium/high-risk actions without asking (evaluation only)",
        )
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    if args.cmd == "check":
        return cmd_check(settings)
    if args.cmd == "investigate":
        return cmd_investigate(settings, args.timeout)
    if args.cmd == "respond":
        return cmd_investigate(settings, args.timeout, act=True, approve_all=args.approve_all)
    return cmd_scenario(settings, args.id, args.keep, args.act, args.approve_all)


if __name__ == "__main__":
    sys.exit(main())
