from __future__ import annotations
import os
from dataclasses import dataclass


@dataclass
class Config:
    llm_backend: str = "anthropic"
    model: str = "claude-sonnet-4-6"
    enable_planning: bool = True
    enable_persistence: bool = True
    enable_team: bool = True
    enable_compact: bool = True


def load_config(env: dict | None = None) -> Config:
    e = env if env is not None else os.environ
    return Config(
        llm_backend=e.get("OTTER_LLM_BACKEND", "anthropic"),
        model=e.get("OTTER_MODEL", "claude-sonnet-4-6"),
    )
