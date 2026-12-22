"""All tunables in one place. Each can be overridden with an SRE_AGENT_* env var."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, Field

from common.ports import host_url  # demo/ is on the path (agent/__init__.py)

REPO_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseModel):
    # Where things are (host-side addresses from docker-compose.yml)
    prometheus_url: str = host_url("prometheus")
    gateway_url: str = host_url("gateway")
    compose_project: str = "sre-demo"
    config_root: Path = REPO_ROOT / "runs" / "config"
    prom_targets_dir: Path = REPO_ROOT / "runs" / "prom-targets"
    runs_dir: Path = REPO_ROOT / "runs"

    # LLM
    model: str = "llama3.1:8b"
    ollama_url: str = "http://localhost:11434"
    num_ctx: int = 8192
    llm_timeout_s: float = 300.0

    # Caps per incident (hitting any of them means: stop and escalate to a human)
    max_steps: int = 8  # LLM calls, retries included
    max_gather_calls: int = 5  # read tools the model may choose (after automatic triage)
    max_incident_tokens: int = 30_000
    max_incident_seconds: float = 600.0
    prompt_token_budget: int = 6_000  # estimated tokens per prompt; must fit num_ctx

    # Acting (phase 4). The kill switch is checked again right before every action.
    kill: bool = False  # SRE_AGENT_KILL=1 refuses every write action
    kill_file: Path = REPO_ROOT / "runs" / "KILL"  # so does this file existing
    cooldown_s: float = 300.0  # per service, after any write action on it
    lock_stale_s: float = 900.0  # an action lock older than this is from a dead process
    max_fixes: int = Field(2, ge=1, le=2)  # tries per incident before a human takes over
    verify_timeout_s: float = 180.0  # how long recovery may take before escalating
    verify_poll_s: float = 5.0
    # Consecutive healthy checks (35 s) before calling it recovered. A restart clears a
    # leak for a few seconds, so two quick checks would mistake that for a fix.
    verify_passes: int = 8

    # Limits on what tools return to the model
    max_tool_tokens: int = 300
    http_timeout_s: float = 5.0

    @classmethod
    def from_env(cls) -> Settings:
        overrides = {}
        for name in cls.model_fields:
            value = os.environ.get(f"SRE_AGENT_{name.upper()}")
            if value is not None:
                overrides[name] = value
        return cls(**overrides)
