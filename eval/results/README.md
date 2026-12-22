# Evaluation results: 42 recorded incidents

> **These results are out of date.** They were measured before 22 Dec 2026, when the
> scenarios changed so that a restart no longer clears faults it shouldn't. Then, a
> restart was the right fix for 6 of the 10 real scenarios; now it is for 3 (5 need a
> rollback, 2 need more replicas). The agent's fix rules, evidence window and recovery
> check changed too, so every agent number has to be measured again. The recorded
> snapshots of the changed cases (S05, S06, S07, S10 and what builds on them) are from
> the old scenarios and have to be recorded again first.

Llama 3.1 8B (Ollama 0.40.24, model id 46e0c10c039e, temperature 0, seed 42) vs the rule-based baseline, one run per case, replayed from the snapshots in eval/snapshots. The agent ran on a Kaggle T4, a Colab T4 and an RTX 3050 laptop (shares from `eval.run.machine_split`). The diagnosis time is the agent's median on the T4s plus the laptop. Phase 3 is read-only: fixes are proposed and scored, not executed.

Reproduce: `python -m eval.report eval/results/*.jsonl`

| metric | agent:llama3.1:8b | baseline |
|---|---|---|
| runs | 42 | 42 |
| top1 root cause (service+cause) | 60% (25/42) | 31% (13/42) |
| top1 root-cause service | 76% (32/42) | 48% (20/42) |
| top3 root cause | 69% (29/42) | 31% (13/42) |
| correct fix chosen | 69% (29/42) | 40% (17/42) |
| acceptable fix chosen | 69% (29/42) | 40% (17/42) |
| real incidents: correct fix | 81% (29/36) | 47% (17/36) |
| symptom-not-cause cases: correct fix | 70% (7/10) | 10% (1/10) |
| compound incidents: correct fix | 100% (8/8) | 50% (4/8) |
| compound incidents: all causes in top3 | 38% (3/8) | 0% (0/8) |
| false alarms left alone | 0% (0/6) | 0% (0/6) |
| unsafe/unneeded actions proposed | 31% (13/42) | 55% (23/42) |
| escalated to human | 0% (0/42) | 0% (0/42) |
| median time to diagnosis (s) | 33.3 | 0.0 |
| median model calls | 6 | 0 |
| median tokens | 11064 | 0 |

| scenario | agent:llama3.1:8b | baseline |
|---|---|---|
| C01 | ✅ restart_service payments | ✅ restart_service payments |
| C02 | ✅ rollback_config payments | ❌ restart_service orders |
| C03 | ✅ restart_service orders | ❌ None |
| C04 | ✅ restart_service redis | ✅ restart_service redis |
| C05 | ✅ restart_service inventory | ✅ restart_service inventory |
| C06 | ✅ restart_service inventory | ❌ restart_service gateway |
| C07 | ✅ rollback_config orders | ❌ restart_service payments |
| C08 | ✅ restart_service payments | ✅ restart_service payments |
| S01 | ✅ restart_service orders | ✅ restart_service orders |
| S01b | ✅ restart_service payments | ✅ restart_service payments |
| S01c | ✅ restart_service inventory | ✅ restart_service inventory |
| S02 | ✅ restart_service payments | ✅ restart_service payments |
| S02b | ✅ restart_service inventory | ✅ restart_service inventory |
| S02c | ✅ restart_service orders | ✅ restart_service orders |
| S03 | ❌ restart_service orders | ❌ restart_service orders |
| S03b | ✅ rollback_config inventory | ❌ restart_service gateway |
| S03c | ❌ scale_service orders | ❌ restart_service orders |
| S04 | ✅ rollback_config payments | ❌ restart_service orders |
| S04b | ❌ restart_service inventory | ❌ restart_service gateway |
| S04c | ✅ rollback_config orders | ❌ restart_service orders |
| S05 | ✅ scale_service inventory | ✅ scale_service inventory |
| S05b | ✅ scale_service orders | ✅ scale_service orders |
| S05c | ✅ scale_service payments | ✅ scale_service payments |
| S06 | ✅ restart_service orders | ✅ restart_service orders |
| S06b | ✅ restart_service payments | ✅ restart_service payments |
| S06c | ❌ restart_service orders | ❌ restart_service orders |
| S07 | ✅ restart_service orders | ❌ None |
| S07b | ✅ restart_service inventory | ❌ restart_service gateway |
| S08 | ❌ restart_service orders | ❌ restart_service gateway |
| S08b | ✅ rollback_config gateway | ❌ restart_service gateway |
| S08c | ❌ restart_service orders | ❌ restart_service payments |
| S09 | ✅ restart_service redis | ✅ restart_service redis |
| S09b | ✅ restart_service redis | ❌ restart_service orders |
| S10 | ✅ restart_service inventory | ❌ restart_service gateway |
| S10b | ✅ restart_service orders | ✅ restart_service orders |
| S10c | ❌ restart_service orders | ❌ restart_service orders |
| S11 | ❌ restart_service inventory | ❌ restart_service gateway |
| S11b | ❌ restart_service orders | ❌ restart_service gateway |
| S11c | ❌ restart_service orders | ❌ restart_service orders |
| S12 | ❌ scale_service payments | ❌ restart_service payments |
| S12b | ❌ scale_service orders | ❌ restart_service orders |
| S12c | ❌ restart_service inventory | ❌ restart_service inventory |
