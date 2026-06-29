from __future__ import annotations
import os
from dataclasses import dataclass

_TRUTHY = {"1", "true", "yes", "on"}


def _bool(env: dict, key: str) -> bool:
    return env.get(key, "").strip().lower() in _TRUTHY


@dataclass
class Config:
    llm_backend: str = "anthropic"
    model: str = "claude-sonnet-4-6"
    enable_planning: bool = True
    enable_persistence: bool = True
    enable_team: bool = True
    enable_compact: bool = True
    # Phase 3 mechanisms — default False (zero regression).
    enable_permissions: bool = False
    enable_hooks: bool = False
    enable_memory: bool = False
    enable_system_prompt: bool = False
    enable_error_recovery: bool = False
    enable_cron: bool = False
    enable_mcp: bool = False


def load_config(env: dict | None = None) -> Config:
    e = env if env is not None else os.environ
    return Config(
        llm_backend=e.get("OTTER_LLM_BACKEND", "anthropic"),
        model=e.get("OTTER_MODEL", "claude-sonnet-4-6"),
        enable_permissions=_bool(e, "OTTER_ENABLE_PERMISSIONS"),
        enable_hooks=_bool(e, "OTTER_ENABLE_HOOKS"),
        enable_memory=_bool(e, "OTTER_ENABLE_MEMORY"),
        enable_system_prompt=_bool(e, "OTTER_ENABLE_SYSTEM_PROMPT"),
        enable_error_recovery=_bool(e, "OTTER_ENABLE_ERROR_RECOVERY"),
        enable_cron=_bool(e, "OTTER_ENABLE_CRON"),
        enable_mcp=_bool(e, "OTTER_ENABLE_MCP"),
    )
