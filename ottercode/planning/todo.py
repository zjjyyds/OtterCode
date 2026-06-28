from __future__ import annotations
from dataclasses import dataclass, field
from ottercode.core.tools import ToolSpec, ToolResult

VALID_STATUSES = {"pending", "in_progress", "completed"}
NAG_THRESHOLD = 3


@dataclass
class TodoState:
    current: list = field(default_factory=list)
    rounds_since_update: int = 0

    def bump_rounds(self) -> None:
        self.rounds_since_update += 1

    def reset_rounds(self) -> None:
        self.rounds_since_update = 0

    def should_nag(self) -> bool:
        return self.rounds_since_update >= NAG_THRESHOLD


def _normalize(todos) -> list[dict]:
    out = []
    for t in todos:
        status = t.get("status", "pending")
        if status not in VALID_STATUSES:
            status = "pending"
        out.append({"content": t.get("content", ""), "status": status})
    return out


def run_todo_write(todos, state: TodoState) -> str:
    state.current = _normalize(todos)
    state.reset_rounds()
    n = len(state.current)
    return f"Updated {n} tasks"


def todo_spec(state: TodoState) -> ToolSpec:
    return ToolSpec(
        "todo_write",
        "Create and manage a task list for your current coding session.",
        {"type": "object",
         "properties": {"todos": {"type": "array",
                                  "items": {"type": "object",
                                            "properties": {
                                                "content": {"type": "string"},
                                                "status": {"type": "string",
                                                           "enum": ["pending", "in_progress", "completed"]}},
                                            "required": ["content", "status"]}}},
         "required": ["todos"]},
        lambda todos: ToolResult(run_todo_write(todos, state)),
    )


def make_pre_turn(state: TodoState):
    """Pre-turn hook that injects a nag reminder when todos are stale."""
    def pre_turn(messages):
        if state.should_nag() and messages:
            messages.append({"role": "user",
                             "content": "<reminder>Update your todos.</reminder>"})
            state.reset_rounds()
        state.bump_rounds()
    return pre_turn
