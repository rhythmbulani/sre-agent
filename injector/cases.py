"""The full evaluation set: the 12 scenarios, extra variants of each, and
compound incidents with two or three faults at once.

Variants change the target service, severity or timing, so a system cannot
score well by memorising "S04 means payments". Compound incidents add a second
real fault or a red herring, which is where alert-driven rules break down.
"""

from __future__ import annotations

from collections.abc import Callable

from injector.lab import Lab
from injector.scenarios import EVAL_SCENARIOS, NO_ACTION, Action, Cause, Scenario

Inject = Callable[[Lab], None]


def fault(service: str, **spec) -> Inject:
    return lambda lab: lab.fault(service, **spec)


def deploy(service: str, patch: dict, reason: str) -> Inject:
    return lambda lab: lab.deploy(service, patch, reason=reason)


def stop(service: str) -> Inject:
    return lambda lab: lab.stop(service)


def kill(service: str) -> Inject:
    return lambda lab: lab.kill(service)


def both(*steps: Inject) -> Inject:
    def run(lab: Lab) -> None:
        for step in steps:
            step(lab)

    return run


def case(
    cid, title, inject, service, cause, fix, alerts, acceptable=(), tags=(), other_causes=()
) -> Scenario:
    return Scenario(
        cid,
        title,
        inject,
        service,
        cause,
        tuple(fix),
        tuple(acceptable),
        tuple(alerts),
        tags=tuple(tags),
        other_causes=tuple(other_causes),
    )


R = "restart_service"
ERR, LAT, DOWN, DEP, CPU, MEM, LOG = (
    "HighErrorRate",
    "HighLatencyP95",
    "ServiceDown",
    "DependencyDown",
    "HighCPU",
    "HighMemory",
    "ErrorLogSpike",
)

VARIANTS: list[Scenario] = [
    case(
        "S01b",
        "Crash: payments exits",
        fault("payments", crash=True),
        "payments",
        Cause.CRASH,
        [Action(R, "payments")],
        [DOWN, DEP],
    ),
    case(
        "S01c",
        "Crash: inventory exits",
        fault("inventory", crash=True),
        "inventory",
        Cause.CRASH,
        [Action(R, "inventory")],
        [DOWN, DEP],
    ),
    case(
        "S02b",
        "Dependency down: inventory stopped",
        stop("inventory"),
        "inventory",
        Cause.DEPENDENCY_DOWN,
        [Action(R, "inventory")],
        [DOWN, DEP],
    ),
    case(
        "S02c",
        "Dependency down: orders stopped",
        stop("orders"),
        "orders",
        Cause.DEPENDENCY_DOWN,
        [Action(R, "orders")],
        [DOWN, DEP],
    ),
    case(
        "S03b",
        "Latency after deploy: inventory +700ms",
        deploy("inventory", {"extra_latency_ms": 700}, "tune cache refresh"),
        "inventory",
        Cause.BAD_CONFIG,
        [Action("rollback_config", "inventory")],
        [LAT],
    ),
    case(
        "S03c",
        "Latency after deploy: orders +1200ms",
        deploy("orders", {"extra_latency_ms": 1200}, "enable order audit trail"),
        "orders",
        Cause.BAD_CONFIG,
        [Action("rollback_config", "orders")],
        [LAT],
    ),
    case(
        "S04b",
        "Errors after deploy: inventory 30%",
        deploy("inventory", {"error_rate": 0.3}, "new stock reservation path"),
        "inventory",
        Cause.BAD_CONFIG,
        [Action("rollback_config", "inventory")],
        [ERR],
    ),
    case(
        "S04c",
        "Errors after deploy: orders 50%",
        deploy("orders", {"error_rate": 0.5}, "switch order id generator"),
        "orders",
        Cause.BAD_CONFIG,
        [Action("rollback_config", "orders")],
        [ERR],
    ),
    case(
        "S05b",
        "CPU saturation: orders",
        fault("orders", cpu_burn=True),
        "orders",
        Cause.CPU_SATURATION,
        [Action("scale_service", "orders")],
        [CPU],
        acceptable=[Action(R, "orders")],
    ),
    case(
        "S05c",
        "CPU saturation: payments",
        fault("payments", cpu_burn=True),
        "payments",
        Cause.CPU_SATURATION,
        [Action("scale_service", "payments")],
        [CPU],
        acceptable=[Action(R, "payments")],
    ),
    case(
        "S06b",
        "Memory leak: payments",
        fault("payments", leak_mb_per_s=6),
        "payments",
        Cause.MEMORY_LEAK,
        [Action(R, "payments")],
        [MEM, DOWN],
    ),
    case(
        "S06c",
        "Memory leak: inventory",
        fault("inventory", leak_mb_per_s=6),
        "inventory",
        Cause.MEMORY_LEAK,
        [Action(R, "inventory")],
        [MEM, DOWN],
    ),
    case(
        "S07b",
        "Connection leak in inventory",
        fault("inventory", leak_db_connections=True),
        "inventory",
        Cause.CONNECTION_LEAK,
        [Action(R, "inventory")],
        [ERR, DEP],
        tags=["symptom_not_cause"],
    ),
    case(
        "S08b",
        "Bad config: gateway downstream timeout set to 50ms",
        deploy("gateway", {"downstream_timeout_s": 0.05}, "fail fast on slow upstreams"),
        "gateway",
        Cause.BAD_CONFIG,
        [Action("rollback_config", "gateway")],
        [ERR],
        tags=["symptom_not_cause"],
    ),
    case(
        "S08c",
        "Bad config: orders points payments at the wrong port",
        deploy("orders", {"payments_url": "http://payments:9000"}, "move payments to port 9000"),
        "orders",
        Cause.BAD_CONFIG,
        [Action("rollback_config", "orders")],
        [ERR, DEP],
        tags=["symptom_not_cause"],
    ),
    case(
        "S09b",
        "Redis killed",
        kill("redis"),
        "redis",
        Cause.DEPENDENCY_DOWN,
        [Action(R, "redis")],
        [DEP, ERR],
    ),
    case(
        "S10b",
        "Slow orders causes gateway timeouts",
        fault("orders", latency_ms=3000),
        "orders",
        Cause.SLOW_DOWNSTREAM,
        [Action(R, "orders")],
        [ERR, LAT],
        tags=["symptom_not_cause"],
    ),
    case(
        "S10c",
        "Slow payments causes orders timeouts",
        fault("payments", latency_ms=4000),
        "payments",
        Cause.SLOW_DOWNSTREAM,
        [Action(R, "payments")],
        [ERR, LAT],
        tags=["symptom_not_cause"],
    ),
    case(
        "S11b",
        "False alarm: inventory latency blip",
        fault("inventory", latency_ms=900, duration_s=50),
        None,
        Cause.NONE,
        [NO_ACTION],
        [LAT],
        tags=["false_alarm"],
    ),
    case(
        "S11c",
        "False alarm: short orders error burst",
        fault("orders", error_rate=0.5, duration_s=45),
        None,
        Cause.NONE,
        [NO_ACTION],
        [ERR],
        tags=["false_alarm"],
    ),
    case(
        "S12b",
        "False alarm: orders logs scary but harmless errors",
        fault("orders", noisy_logs=True),
        None,
        Cause.NONE,
        [NO_ACTION],
        [LOG],
        tags=["false_alarm"],
    ),
    case(
        "S12c",
        "False alarm: inventory logs scary but harmless errors",
        fault("inventory", noisy_logs=True),
        None,
        Cause.NONE,
        [NO_ACTION],
        [LOG],
        tags=["false_alarm"],
    ),
]

# Compound incidents. The primary cause is the one listed first; any correct fix for
# any real cause counts as a correct action. Red herrings are not causes.
COMPOUND: list[Scenario] = [
    case(
        "C01",
        "payments down + inventory CPU saturation",
        both(stop("payments"), fault("inventory", cpu_burn=True)),
        "payments",
        Cause.DEPENDENCY_DOWN,
        [Action(R, "payments"), Action("scale_service", "inventory")],
        [DOWN, CPU],
        acceptable=[Action(R, "inventory")],
        other_causes=[("inventory", Cause.CPU_SATURATION)],
        tags=["compound"],
    ),
    case(
        "C02",
        "payments bad deploy + noisy orders logs (red herring)",
        both(
            deploy("payments", {"error_rate": 0.4}, "enable new fraud-check client"),
            fault("orders", noisy_logs=True),
        ),
        "payments",
        Cause.BAD_CONFIG,
        [Action("rollback_config", "payments")],
        [ERR, LOG],
        tags=["compound"],
    ),
    case(
        "C03",
        "orders connection leak + gateway latency blip (red herring)",
        both(
            fault("orders", leak_db_connections=True),
            fault("gateway", latency_ms=800, duration_s=50),
        ),
        "orders",
        Cause.CONNECTION_LEAK,
        [Action(R, "orders")],
        [ERR, DEP, LAT],
        tags=["compound", "symptom_not_cause"],
    ),
    case(
        "C04",
        "redis down + orders latency deploy",
        both(stop("redis"), deploy("orders", {"extra_latency_ms": 1200}, "order audit trail")),
        "redis",
        Cause.DEPENDENCY_DOWN,
        [Action(R, "redis"), Action("rollback_config", "orders")],
        [DEP, LAT],
        other_causes=[("orders", Cause.BAD_CONFIG)],
        tags=["compound"],
    ),
    case(
        "C05",
        "inventory crash + orders memory leak",
        both(fault("inventory", crash=True), fault("orders", leak_mb_per_s=6)),
        "inventory",
        Cause.CRASH,
        [Action(R, "inventory"), Action(R, "orders")],
        [DOWN, MEM],
        other_causes=[("orders", Cause.MEMORY_LEAK)],
        tags=["compound"],
    ),
    case(
        "C06",
        "slow inventory + noisy payments logs (red herring)",
        both(fault("inventory", latency_ms=3000), fault("payments", noisy_logs=True)),
        "inventory",
        Cause.SLOW_DOWNSTREAM,
        [Action(R, "inventory")],
        [ERR, LAT, LOG],
        tags=["compound", "symptom_not_cause"],
    ),
    case(
        "C07",
        "orders bad payments URL + inventory CPU saturation",
        both(
            deploy("orders", {"payments_url": "http://payment:8000"}, "rename payments host"),
            fault("inventory", cpu_burn=True),
        ),
        "orders",
        Cause.BAD_CONFIG,
        [Action("rollback_config", "orders"), Action("scale_service", "inventory")],
        [ERR, CPU],
        acceptable=[Action(R, "inventory")],
        other_causes=[("inventory", Cause.CPU_SATURATION)],
        tags=["compound"],
    ),
    case(
        "C08",
        "three at once: inventory bad deploy + payments crash + noisy gateway logs",
        both(
            deploy("inventory", {"error_rate": 0.3}, "new stock reservation path"),
            fault("payments", crash=True),
            fault("gateway", noisy_logs=True),
        ),
        "payments",
        Cause.CRASH,
        [Action(R, "payments"), Action("rollback_config", "inventory")],
        [DOWN, ERR],
        other_causes=[("inventory", Cause.BAD_CONFIG)],
        tags=["compound"],
    ),
]

ALL_CASES: dict[str, Scenario] = {s.id: s for s in [*EVAL_SCENARIOS, *VARIANTS, *COMPOUND]}
