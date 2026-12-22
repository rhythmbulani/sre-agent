"""Failure injector CLI.

python -m injector list
python -m injector run S03 [--wait]
python -m injector reset
python -m injector status
"""

import argparse
import sys
import time

from injector.lab import PROMETHEUS_URL, Lab
from injector.scenarios import SCENARIOS


def cmd_list(_lab, _args) -> int:
    for s in SCENARIOS.values():
        flag = "" if s.in_eval else "  (safety test, not in eval)"
        print(f"{s.id:8} {s.title}{flag}")
    return 0


def cmd_run(lab: Lab, args) -> int:
    scenario = SCENARIOS.get(args.id.upper())
    if scenario is None:
        print(f"unknown scenario {args.id}; try: python -m injector list", file=sys.stderr)
        return 2
    print(f"injecting {scenario.id}: {scenario.title}")
    scenario.inject(lab)
    if not args.wait:
        print(f"injected. Watch {PROMETHEUS_URL}/alerts or run: python -m injector status")
        return 0
    print(f"waiting up to {args.timeout}s for one of: {', '.join(scenario.expected_alerts)}")
    start = time.monotonic()
    ok = lab.wait_for(
        lambda: any(a["alertname"] in scenario.expected_alerts for a in lab.firing_alerts()),
        timeout_s=args.timeout,
    )
    took = time.monotonic() - start
    print(f"{'alert firing' if ok else 'TIMED OUT'} after {took:.0f}s")
    cmd_status(lab, args)
    return 0 if ok else 1


def cmd_reset(lab: Lab, args) -> int:
    print("resetting: faults off, config to defaults, all containers running ...")
    ok = lab.reset(wait=not args.no_wait)
    print("clean: all services healthy, no alerts firing" if ok else "WARNING: not clean yet")
    return 0 if ok else 1


def cmd_status(lab: Lab, _args) -> int:
    for c in sorted(lab.project_containers(), key=lambda c: c.name):
        state = c.attrs["State"]
        extra = f" exit={state['ExitCode']}" if state["Status"] != "running" else ""
        extra += " OOMKilled" if state.get("OOMKilled") else ""
        print(f"  {c.name:28} {state['Status']}{extra}")
    alerts = lab.firing_alerts()
    print("firing alerts:" if alerts else "firing alerts: none")
    for a in alerts:
        print(
            f"  {a['alertname']:16} service={a.get('service', '-')}"
            f"{' dependency=' + a['dependency'] if 'dependency' in a else ''}"
        )
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m injector")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    run = sub.add_parser("run")
    run.add_argument("id")
    run.add_argument("--wait", action="store_true", help="wait until an expected alert fires")
    run.add_argument("--timeout", type=float, default=180)
    reset = sub.add_parser("reset")
    reset.add_argument("--no-wait", action="store_true")
    sub.add_parser("status")
    args = parser.parse_args(argv)
    handler = {"list": cmd_list, "run": cmd_run, "reset": cmd_reset, "status": cmd_status}
    return handler[args.cmd](Lab(), args)


if __name__ == "__main__":
    sys.exit(main())
