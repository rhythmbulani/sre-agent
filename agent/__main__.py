"""SRE agent CLI.

python -m agent check                 # is Ollama up and the model pulled?
python -m agent investigate           # wait for an alert, then diagnose it
python -m agent scenario S03          # reset, inject S03, diagnose, score vs ground truth
"""

from __future__ import annotations

import argparse
import sys

import httpx

from agent.detect import wait_for_incident
from agent.llm import make_provider
from agent.loop import InvestigationResult, Investigator
from agent.settings import Settings
from agent.tools import ToolContext


def print_result(r: InvestigationResult) -> None:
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
            + "   (not executed: read-only mode)"
        )
    else:
        print(f"escalated: {r.escalation_reason}")
    print(
        f"cost: {r.steps} model calls, {r.tokens} tokens, {r.seconds:.0f}s, "
        f"{r.invalid_outputs} invalid outputs"
    )
    print(f"report: {r.report_path}")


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


def cmd_investigate(settings: Settings, timeout: float) -> int:
    ctx = ToolContext.from_settings(settings)
    print("waiting for a firing alert ...")
    incident = wait_for_incident(ctx.prom, timeout_s=timeout)
    if incident is None:
        print("no alert fired")
        return 1
    result = Investigator(make_provider(settings), ctx).investigate(incident)
    print_result(result)
    return 0


def cmd_scenario(settings: Settings, sid: str, keep: bool) -> int:
    from injector.lab import Lab
    from injector.scenarios import SCENARIOS

    scenario = SCENARIOS[sid.upper()]
    lab = Lab()
    print(f"resetting, then injecting {scenario.id}: {scenario.title}")
    if not lab.reset(wait=True):
        print("stack did not reset cleanly")
        return 1
    scenario.inject(lab)
    ctx = ToolContext.from_settings(settings)
    incident = wait_for_incident(ctx.prom, timeout_s=240, only=set(scenario.expected_alerts))
    if incident is None:
        print("expected alert never fired")
        return 1
    result = Investigator(make_provider(settings), ctx).investigate(incident)
    print_result(result)
    if result.diagnosis:
        top = result.diagnosis.hypotheses[0]
        expected = scenario.root_cause_service or "none"
        ok = top.service == expected and top.cause.value == scenario.cause.value
        in_top3 = any(
            h.service == expected and h.cause.value == scenario.cause.value
            for h in result.diagnosis.hypotheses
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
    sc = sub.add_parser("scenario")
    sc.add_argument("id")
    sc.add_argument("--keep", action="store_true", help="leave the fault in place afterwards")
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    if args.cmd == "check":
        return cmd_check(settings)
    if args.cmd == "investigate":
        return cmd_investigate(settings, args.timeout)
    return cmd_scenario(settings, args.id, args.keep)


if __name__ == "__main__":
    sys.exit(main())
