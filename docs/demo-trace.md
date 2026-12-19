# Demo trace: a bad deploy, diagnosed, approved, rolled back, verified

A real run with Llama 3.1 8B on CPU (`python -m agent scenario S04c --act`).
The injector deploys a bad orders config (50% errors). The agent investigates
read-only, proposes a config rollback (high risk), waits for a typed `yes`,
rolls back, and verifies recovery. Unedited terminal output:

```text
resetting, then injecting S04c: Errors after deploy: orders 50%

=== APPROVAL NEEDED (high risk) for incident inc-20261219-150614 ===
what is happening: Orders service is experiencing high error rate and errors in logs, possibly due to a recent config deploy or issues with payments service.
proposed action:   rollback_config service=orders
why:               The errors started with the orders deploy; rolling back restores the original error_rate.
  evidence: [2] orders config deploy changed error_rate 50s ago
  evidence: [5] orders logs: 99 'payments returned an error' errors
  evidence: [3] orders error_rate is 33.9%
Type 'yes' to run it, anything else to reject: 
=== inc-20261219-150614: diagnosed ===
  alert: HighErrorRate (critical) service=orders: orders 5xx rate is 33.51%
timeline:
     0.1s [1] get_service_status({}) (triage)
     0.1s [2] get_recent_changes({}) (triage)
     0.1s [3] query_metrics({'metric': 'error_rate'}) (triage)
     0.1s [4] query_metrics({'metric': 'p95_latency'}) (triage)
    33.4s [5] search_logs({'service': 'orders', 'minutes': 10})
    73.4s [6] search_logs({'service': 'payments', 'minutes': 10})
   116.7s [7] search_logs({'service': 'inventory', 'minutes': 10})
   157.5s [8] query_metrics({'metric': 'db_connections', 'service': 'orders'})
   200.8s [9] query_metrics({'metric': 'dependency_up', 'service': 'payments'})
   200.8s gather stopped: 5 tool calls used
summary: Orders service is experiencing high error rate and errors in logs, possibly due to a recent config deploy or issues with payments service.
  #1 orders / bad_config  (80%)
      [2] orders config deploy changed error_rate 50s ago
      [5] orders logs: 99 'payments returned an error' errors
      [3] orders error_rate is 33.9%
  #2 payments / dependency_down  (20%)
      [5] orders logs: 99 'payments returned an error' errors
      [6] payments logs: 83 'payment processor error' errors
  #3 orders / slow_downstream  (10%)
      [5] orders logs: 99 'payments returned an error' errors
      [4] orders p95_latency is 24ms
proposed action: rollback_config orders
cost: 6 model calls, 11126 tokens, 349s, 0 invalid outputs

=== response: recovered ===
action: {'tool': 'rollback_config', 'service': 'orders'}
policy: tier: high risk: needs human approval
approval: approved by human
executed: rolled back orders config: error_rate 0.5->0.0
verify: recovered: verified after 56s (12 checks)
time to recovery: 404s
report: /home/user/sre-agent/runs/incidents/inc-20261219-150614/report.md
ground truth: orders / bad_config -> top-1 CORRECT, top-3 yes
```

The incident report it wrote (`runs/incidents/<id>/report.md`):

```markdown
# orders: bad_config

_Incident inc-20261219-150614, written 2026-12-19T15:12:59+00:00 by the SRE agent_

## Summary
Orders service is experiencing high error rate and errors in logs, possibly due to a recent config deploy or issues with payments service.

## Root cause
orders / bad_config (confidence 80%). Other hypotheses: #2 payments/dependency_down (20%); #3 orders/slow_downstream (10%).

## Evidence
- [2] orders config deploy changed error_rate 50s ago
- [5] orders logs: 99 'payments returned an error' errors
- [3] orders error_rate is 33.9%

## Actions taken
- Executed: rollback_config service=orders, approved by human. Result: rolled back orders config: error_rate 0.5->0.0

## Outcome
Recovered. recovered: verified after 56s (12 checks)

## Follow-ups
- Investigation: 6 model calls, 11126 tokens, 349s, 9 observations.
- Time from investigation start to verified recovery: 404s.
```

And a run where it got it wrong. In live S04 the model blamed payments itself
instead of the deploy and restarted it. Verification saw the alerts were still
firing, and the agent escalated instead of trying something else:

```text
=== response: not_recovered ===
action: {'tool': 'restart_service', 'service': 'payments'}
policy: tier: low risk: runs automatically
executed: restarted payments: sre-demo-payments-1 running/healthy
verify: NOT recovered after 182s: alerts firing: HighErrorRate/gateway, HighErrorRate/orders, HighErrorRate/payments; smoke check fail; service healthy: True
reason: ...; escalating instead of retrying
ground truth: payments / bad_config -> top-1 WRONG, top-3 no
```
