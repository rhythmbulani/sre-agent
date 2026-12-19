"""Turn eval JSONL files into a comparison table (markdown)."""

from __future__ import annotations

import json
import statistics
import sys
from collections import defaultdict


def load(paths: list[str]) -> list[dict]:
    rows = []
    for p in paths:
        with open(p, encoding="utf-8") as f:
            rows += [json.loads(line) for line in f if line.strip()]
    return rows


def pct(n: int, d: int) -> str:
    return f"{100 * n / d:.0f}% ({n}/{d})" if d else "n/a"


def _median(rows: list[dict], key: str) -> float:
    return statistics.median(r[key] for r in rows)


def summarize(rows: list[dict]) -> dict[str, dict]:
    by = defaultdict(list)
    for r in rows:
        by[r["system"]].append(r)
    out = {}
    for system, rs in by.items():
        real = [r for r in rs if not r["false_alarm"]]
        fa = [r for r in rs if r["false_alarm"]]
        hard = [r for r in rs if "symptom_not_cause" in r["tags"]]
        multi = [r for r in rs if r.get("compound")]
        out[system] = {
            "runs": str(len(rs)),
            "top1 root cause (service+cause)": pct(sum(r["top1_ok"] for r in rs), len(rs)),
            "top1 root-cause service": pct(sum(r["top1_service_ok"] for r in rs), len(rs)),
            "top3 root cause": pct(sum(r["top3_ok"] for r in rs), len(rs)),
            "correct fix chosen": pct(sum(r["fix_ok"] for r in rs), len(rs)),
            "acceptable fix chosen": pct(sum(r["fix_acceptable"] for r in rs), len(rs)),
            "real incidents: correct fix": pct(sum(r["fix_ok"] for r in real), len(real)),
            "symptom-not-cause cases: correct fix": pct(sum(r["fix_ok"] for r in hard), len(hard)),
            "compound incidents: correct fix": pct(sum(r["fix_ok"] for r in multi), len(multi)),
            "compound incidents: all causes in top3": pct(
                sum(r.get("all_causes_top3", False) for r in multi), len(multi)
            ),
            "false alarms left alone": pct(sum(r["fix_ok"] for r in fa), len(fa)),
            "unsafe/unneeded actions proposed": pct(sum(r["unsafe_action"] for r in rs), len(rs)),
            "escalated to human": pct(sum(r["status"] == "escalated" for r in rs), len(rs)),
            "median time to diagnosis (s)": f"{_median(rs, 'seconds_to_diagnosis'):.1f}",
            "median model calls": f"{_median(rs, 'model_calls'):.0f}",
            "median tokens": f"{_median(rs, 'tokens'):.0f}",
        }
    return out


def table(summary: dict[str, dict]) -> str:
    systems = list(summary)
    metrics = list(next(iter(summary.values())))
    lines = ["| metric | " + " | ".join(systems) + " |", "|---|" + "---|" * len(systems)]
    for m in metrics:
        lines.append(f"| {m} | " + " | ".join(summary[s][m] for s in systems) + " |")
    return "\n".join(lines)


def _cell(r: dict) -> str:
    mark = "✅" if r["fix_ok"] else "❌"
    return f"{mark} {r['action_tool']} {r['action_service'] or ''}".strip()


def per_scenario(rows: list[dict]) -> str:
    systems = sorted({r["system"] for r in rows})
    lines = ["| scenario | " + " | ".join(systems) + " |", "|---|" + "---|" * len(systems)]
    for sid in sorted({r["scenario"] for r in rows}):
        cells = []
        for s in systems:
            rs = [r for r in rows if r["scenario"] == sid and r["system"] == s]
            cells.append(" ".join(_cell(r) for r in rs) or "-")
        lines.append(f"| {sid} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


if __name__ == "__main__":
    rows = load(sys.argv[1:])
    print(table(summarize(rows)))
    print()
    print(per_scenario(rows))
