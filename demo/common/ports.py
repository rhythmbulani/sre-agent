"""Host ports the demo publishes, in one place.

The defaults sit away from common development ports (8000, 3000, 9090) so the demo
can run next to other projects. Override any of them with an environment
variable, e.g. SRE_DEMO_GATEWAY_PORT=28000. docker-compose.yml reads the same
variables with the same defaults, so the stack, the injector and the agent agree.
"""

from __future__ import annotations

import os

DEFAULT_PORTS = {
    "gateway": 18000,
    "orders": 18001,
    "payments": 18002,
    "inventory": 18003,
    "prometheus": 19090,
    "grafana": 13000,
}


def host_port(name: str) -> int:
    return int(os.environ.get(f"SRE_DEMO_{name.upper()}_PORT", DEFAULT_PORTS[name]))


def host_url(name: str) -> str:
    return f"http://localhost:{host_port(name)}"
