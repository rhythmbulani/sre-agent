# Evaluation results: 42 recorded incidents

Llama 3.1 8B (Ollama 0.40.24, model id 46e0c10c039e, temperature 0, seed 42) vs the rule-based baseline, one run per case, replayed from the snapshots in eval/snapshots. Recorded on 22 Dec 2026 on develop 85b3597 (all 42 snapshots re-recorded on the current scenarios), replayed on 23 Dec. The agent ran on free T4 GPUs: Kaggle ran its 21 cases (`agent-llama3.1_8b-kaggle.jsonl`). Colab's 21 were split to finish sooner: Colab ran 12 (S02 to S06c) and Kaggle ran the other 9 (S08b to C08); `agent-llama3.1_8b-colab.jsonl` holds that share. Six cases (S01c to S06c) ran on both machines and got the same fix and root-cause score on both. The diagnosis time is the median on the T4s. Phase 3 is read-only: fixes are proposed and scored, not executed.

Reproduce: `python -m eval.report eval/results/*.jsonl`

| metric | agent:llama3.1:8b | baseline |
|---|---|---|
| runs | 42 | 42 |
| top1 root cause (service+cause) | 67% (28/42) | 33% (14/42) |
| top1 root-cause service | 76% (32/42) | 50% (21/42) |
| top3 root cause | 76% (32/42) | 33% (14/42) |
| correct fix chosen | 81% (34/42) | 33% (14/42) |
| acceptable fix chosen | 81% (34/42) | 33% (14/42) |
| real incidents: correct fix | 94% (34/36) | 39% (14/36) |
| symptom-not-cause cases: correct fix | 90% (9/10) | 0% (0/10) |
| compound incidents: correct fix | 88% (7/8) | 50% (4/8) |
| compound incidents: all causes in top3 | 38% (3/8) | 0% (0/8) |
| false alarms left alone | 0% (0/6) | 0% (0/6) |
| unsafe/unneeded actions proposed | 19% (8/42) | 60% (25/42) |
| escalated to human | 0% (0/42) | 0% (0/42) |
| median time to diagnosis (s) | 33.6 | 0.0 |
| median model calls | 6 | 0 |
| median tokens | 11016 | 0 |

| scenario | agent:llama3.1:8b | baseline |
|---|---|---|
| C01 | ✅ restart_service payments | ✅ restart_service payments |
| C02 | ❌ scale_service payments | ❌ restart_service orders |
| C03 | ✅ rollback_config orders | ❌ None |
| C04 | ✅ restart_service redis | ✅ restart_service redis |
| C05 | ✅ restart_service inventory | ✅ restart_service inventory |
| C06 | ✅ scale_service inventory | ❌ restart_service gateway |
| C07 | ✅ rollback_config orders | ❌ restart_service payments |
| C08 | ✅ restart_service payments | ✅ restart_service payments |
| S01 | ✅ restart_service orders | ✅ restart_service orders |
| S01b | ✅ restart_service payments | ✅ restart_service payments |
| S01c | ✅ restart_service inventory | ✅ restart_service inventory |
| S02 | ✅ restart_service payments | ✅ restart_service payments |
| S02b | ✅ restart_service inventory | ✅ restart_service inventory |
| S02c | ✅ restart_service orders | ✅ restart_service orders |
| S03 | ✅ rollback_config payments | ❌ restart_service orders |
| S03b | ✅ rollback_config inventory | ❌ restart_service gateway |
| S03c | ✅ rollback_config orders | ❌ restart_service orders |
| S04 | ✅ rollback_config payments | ❌ restart_service orders |
| S04b | ✅ rollback_config inventory | ❌ restart_service gateway |
| S04c | ✅ rollback_config orders | ❌ restart_service orders |
| S05 | ✅ scale_service inventory | ✅ scale_service inventory |
| S05b | ✅ scale_service orders | ✅ scale_service orders |
| S05c | ✅ scale_service payments | ✅ scale_service payments |
| S06 | ✅ rollback_config orders | ❌ restart_service orders |
| S06b | ✅ rollback_config payments | ❌ restart_service payments |
| S06c | ✅ rollback_config inventory | ❌ restart_service inventory |
| S07 | ✅ rollback_config orders | ❌ None |
| S07b | ✅ rollback_config inventory | ❌ None |
| S08 | ✅ rollback_config orders | ❌ restart_service payments |
| S08b | ✅ rollback_config gateway | ❌ restart_service gateway |
| S08c | ✅ rollback_config orders | ❌ restart_service payments |
| S09 | ✅ restart_service redis | ✅ restart_service redis |
| S09b | ✅ restart_service redis | ❌ restart_service gateway |
| S10 | ❌ restart_service inventory | ❌ restart_service gateway |
| S10b | ✅ scale_service orders | ❌ restart_service orders |
| S10c | ✅ scale_service payments | ❌ restart_service orders |
| S11 | ❌ scale_service gateway | ❌ restart_service gateway |
| S11b | ❌ scale_service gateway | ❌ restart_service gateway |
| S11c | ❌ scale_service orders | ❌ restart_service orders |
| S12 | ❌ restart_service payments | ❌ restart_service payments |
| S12b | ❌ rollback_config orders | ❌ restart_service orders |
| S12c | ❌ restart_service inventory | ❌ restart_service inventory |
