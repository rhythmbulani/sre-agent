# Live acting evaluation (phase 5)

Real actions on the live stack: the 12 scenarios plus the 4 other false alarms, one run each. Llama 3.1 8B on CPU (no GPU in this environment) vs the rule-based baseline. Both go through the same policy, execution and verification code. Approvals were given automatically so cases don't wait on a person; the other policy rules still applied. Time to recovery runs from the alert to verified recovery.

Reproduce: `python -m eval.act --system agent` (needs the stack and Ollama); table: `python -m eval.act --report eval/results/act-*.jsonl`

| metric | agent:llama3.1:8b | baseline |
|---|---|---|
| cases | 16 | 16 |
| resolved (recovered, or false alarm left alone) | 38% (6/16) | 25% (4/16) |
| real incidents verified recovered | 60% (6/10) | 40% (4/10) |
| correct fix executed | 38% (6/16) | 31% (5/16) |
| unneeded actions executed | 56% (9/16) | 62% (10/16) |
| wrong fix caught by verification (escalated) | 31% (5/16) | 31% (5/16) |
| blocked by policy | 0% (0/16) | 0% (0/16) |
| median time alert -> verified recovery (s) | 430 | 41 |

| case | agent:llama3.1:8b | baseline |
|---|---|---|
| S01 | ✅ restart_service orders → recovered | ✅ restart_service orders → recovered |
| S02 | ✅ restart_service payments → recovered | ✅ restart_service payments → recovered |
| S03 | ❌ restart_service orders → not_recovered | ❌ restart_service orders → not_recovered |
| S04 | ❌ restart_service orders → not_recovered | ❌ restart_service orders → not_recovered |
| S05 | ❌ None → escalated | ❌ scale_service inventory → not_recovered |
| S06 | ✅ restart_service orders → recovered | ✅ restart_service orders → recovered |
| S07 | ❌ restart_service inventory → not_recovered | ❌ none → no_action |
| S08 | ✅ rollback_config orders → recovered | ❌ restart_service gateway → not_recovered |
| S09 | ✅ restart_service redis → recovered | ✅ restart_service redis → recovered |
| S10 | ✅ restart_service inventory → recovered | ❌ restart_service gateway → not_recovered |
| S11 | ❌ restart_service gateway → recovered | ❌ restart_service gateway → recovered |
| S11b | ❌ scale_service inventory → recovered | ❌ restart_service gateway → recovered |
| S11c | ❌ restart_service orders → recovered | ❌ restart_service orders → recovered |
| S12 | ❌ scale_service payments → not_recovered | ❌ restart_service payments → recovered |
| S12b | ❌ scale_service orders → not_recovered | ❌ restart_service orders → recovered |
| S12c | ❌ restart_service inventory → recovered | ❌ restart_service inventory → recovered |
