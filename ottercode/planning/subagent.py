from __future__ import annotations
from ottercode.core.tools import ToolSpec, ToolResult
from ottercode.core.loop import AgentLoop

SUB_SYSTEM = ("You are a coding agent. Complete the task you were given, "
              "then return a concise summary. Do not delegate further.")


def _extract_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(t for t in texts if t)
    return ""


def spawn_subagent(description: str, client, registry_factory,
                   system: str = SUB_SYSTEM, max_turns: int = 30) -> str:
    """Run a sub-agent with a fresh message list; return only final text."""
    registry = registry_factory()
    loop = AgentLoop(client, registry, system, max_turns=max_turns)
    messages = [{"role": "user", "content": description}]
    loop.run(messages)
    text = _extract_text(messages[-1].get("content")) if messages else ""
    if not text:
        for msg in reversed(messages):
            if msg.get("role") == "assistant":
                text = _extract_text(msg.get("content"))
                if text:
                    break
    return text or "Subagent stopped without a final answer."


def subagent_spec(client, registry_factory, system: str = SUB_SYSTEM) -> ToolSpec:
    return ToolSpec(
        "task",
        "Launch a subagent to handle a complex subtask. Returns only the final conclusion.",
        {"type": "object",
         "properties": {"description": {"type": "string"}},
         "required": ["description"]},
        lambda description: ToolResult(
            spawn_subagent(description, client, registry_factory, system)),
    )
