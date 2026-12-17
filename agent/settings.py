"""All tunables in one place. Each can be overridden with an SRE_AGENT_* env var."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel

REPO_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseModel):
    # Where things are (host-side addresses from docker-compose.yml)
    prometheus_url: str = "http://localhost:9090"
    gateway_url: str = "http://localhost:8000"
    compose_project: str = "sre-demo"
    config_root: Path = REPO_ROOT / "runs" / "config"
    prom_targets_dir: Path = REPO_ROOT / "runs" / "prom-targets"
    runs_dir: Path = REPO_ROOT / "runs"

    # LLM (used from phase 3)
    model: str = "llama3.1:8b"
    ollama_url: str = "http://localhost:11434"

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
