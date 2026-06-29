from __future__ import annotations
import json
from ottercode.paths import workdir

_last_key: str | None = None
_last_prompt: str | None = None


def assemble_system_prompt(context: dict) -> str:
    parts = [
        "You are a coding agent. Act, don't explain.",
        "Available tools: " + ", ".join(context.get("enabled_tools", [])),
        f"Working directory: {context.get('workspace', str(workdir()))}",
    ]
    memories = context.get("memories", "")
    if memories:
        parts.append(f"Relevant memories:\n{memories}")
    extra = context.get("extra", "")
    if extra:
        parts.append(extra)
    return "\n\n".join(parts)


def get_system_prompt(context: dict) -> str:
    global _last_key, _last_prompt
    key = json.dumps(context, sort_keys=True, ensure_ascii=False, default=str)
    if key == _last_key and _last_prompt is not None:
        return _last_prompt
    _last_key = key
    _last_prompt = assemble_system_prompt(context)
    return _last_prompt


def update_context(context: dict, messages: list) -> dict:
    memories = ""
    try:
        from ottercode.context.memory import read_memory_index
        memories = read_memory_index()
    except Exception:
        memories = context.get("memories", "")
    return {
        "enabled_tools": list(context.get("enabled_tools", [])),
        "workspace": str(workdir()),
        "memories": memories,
    }