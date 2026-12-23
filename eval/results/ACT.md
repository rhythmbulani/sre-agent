# Live acting evaluation (phase 5)

Real actions on the live stack: the 12 scenarios, one run each, measured on 22 Dec 2026 on develop 85b3597. Llama 3.1 8B on CPU (no GPU in this environment) vs the rule-based baseline. Both go through the same policy, execution and verification code. Approvals were given automatically so cases don't wait on a person; the other policy rules still applied. Time to recovery runs from the alert to verified recovery; no approval wait is counted.

The agent's times are long because the model ran on CPU: deciding took 355 to 690 s, and running the fix plus verifying recovery took 46 to 101 s after that (median 91 s). With the T4 diagnosis time from the replay run (median 34 s) in place of the CPU time, the 9 recovered incidents would take about 75 to 139 s from alert to verified recovery (median about 121 s). That is an estimate, not a measurement. The baseline is fast (median 76 s) but only fixes the cases where a restart or scale-out is the answer.

Reproduce: `python -m eval.act --system agent` (needs the stack and Ollama); table: `python -m eval.act --report eval/results/act-*.jsonl`

| metric | agent:llama3.1:8b | baseline |
|---|---|---|
| cases | 12 | 12 |
| resolved (recovered, or false alarm left alone) | 75% (9/12) | 33% (4/12) |
| real incidents verified recovered | 90% (9/10) | 40% (4/10) |
| correct fix executed | 75% (9/12) | 33% (4/12) |
| unneeded actions executed | 17% (2/12) | 58% (7/12) |
| wrong fix caught by verification (escalated) | 8% (1/12) | 50% (6/12) |
| blocked by policy | 0% (0/12) | 0% (0/12) |
| median time alert -> verified recovery (s) | 537 | 76 |

| case | agent:llama3.1:8b | baseline |
|---|---|---|
| S01 | ✅ restart_service orders → recovered | ✅ restart_service orders → recovered |
| S02 | ✅ restart_service payments → recovered | ✅ restart_service payments → recovered |
| S03 | ✅ rollback_config payments → recovered | ❌ restart_service orders → not_recovered |
| S04 | ✅ rollback_config payments → recovered | ❌ restart_service orders → not_recovered |
| S05 | ❌ None → escalated | ✅ scale_service inventory → recovered |
| S06 | ✅ rollback_config orders → recovered | ❌ restart_service orders → not_recovered |
| S07 | ✅ rollback_config orders → recovered | ❌ none → no_action |
| S08 | ✅ rollback_config orders → recovered | ❌ restart_service payments → not_recovered |
| S09 | ✅ restart_service redis → recovered | ✅ restart_service redis → recovered |
| S10 | ✅ scale_service inventory → recovered | ❌ restart_service gateway → not_recovered |
| S11 | ❌ scale_service gateway → recovered | ❌ restart_service gateway → recovered |
| S12 | ❌ restart_service payments → not_recovered | ❌ restart_service payments → not_recovered |
