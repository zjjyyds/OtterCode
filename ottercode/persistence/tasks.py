from __future__ import annotations
import json
import time
import random
from dataclasses import dataclass, asdict, field
from pathlib import Path
from ottercode.core.tools import ToolSpec, ToolResult
from ottercode.paths import workdir


@dataclass
class Task:
    id: str
    subject: str
    description: str = ""
    status: str = "pending"            # pending | in_progress | completed
    owner: str | None = None
    blockedBy: list = field(default_factory=list)
    worktree: str | None = None


def _tasks_dir() -> Path:
    d = workdir() / ".tasks"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _task_path(task_id: str) -> Path:
    return _tasks_dir() / f"{task_id}.json"


def create_task(subject: str, description: str = "",
                blockedBy: list | None = None) -> Task:
    task = Task(id=f"task_{int(time.time())}_{random.randint(0, 9999):04d}",
                subject=subject, description=description,
                blockedBy=blockedBy or [])
    save_task(task)
    return task


def save_task(task: Task) -> None:
    _task_path(task.id).write_text(
        json.dumps(asdict(task), indent=2), encoding="utf-8")


def load_task(task_id: str) -> Task:
    return Task(**json.loads(_task_path(task_id).read_text(encoding="utf-8")))


def list_tasks() -> list[Task]:
    return [load_task(p.stem) for p in _tasks_dir().glob("*.json")]


def can_start(task_id: str) -> bool:
    task = load_task(task_id)
    for dep in task.blockedBy:
        if not _task_path(dep).exists():
            return False
        if load_task(dep).status != "completed":
            return False
    return True


def claim_task(task_id: str, owner: str = "agent") -> str:
    task = load_task(task_id)
    if task.status != "pending":
        return f"Task {task_id} not pending (status={task.status})"
    if not can_start(task_id):
        return f"Task {task_id} blocked by dependencies"
    task.status = "in_progress"
    task.owner = owner
    save_task(task)
    return f"Claimed {task_id}"


def complete_task(task_id: str) -> str:
    task = load_task(task_id)
    if task.status != "in_progress":
        return f"Task {task_id} not in_progress"
    task.status = "completed"
    save_task(task)
    unblocked = [t.id for t in list_tasks()
                 if task_id in t.blockedBy and can_start(t.id)]
    return f"Completed {task_id}" + (f"; unblocked: {unblocked}" if unblocked else "")


def task_specs() -> list[ToolSpec]:
    return [
        ToolSpec("create_task", "Create a new task with optional blockedBy dependencies.",
                 {"type": "object",
                  "properties": {"subject": {"type": "string"},
                                 "description": {"type": "string"},
                                 "blockedBy": {"type": "array",
                                               "items": {"type": "string"}}},
                  "required": ["subject"]},
                 lambda subject, description="", blockedBy=None:
                     ToolResult(asdict(create_task(subject, description, blockedBy))["id"])),
        ToolSpec("list_tasks", "List all tasks.",
                 {"type": "object", "properties": {}},
                 lambda: ToolResult(
                     "\n".join(f"{t.id} [{t.status}] {t.subject}" for t in list_tasks()) or "(no tasks)")),
        ToolSpec("get_task", "Get a task by id.",
                 {"type": "object", "properties": {"task_id": {"type": "string"}},
                  "required": ["task_id"]},
                 lambda task_id: ToolResult(json.dumps(asdict(load_task(task_id)), ensure_ascii=False))),
        ToolSpec("claim_task", "Claim a pending task.",
                 {"type": "object", "properties": {"task_id": {"type": "string"}},
                  "required": ["task_id"]},
                 lambda task_id: ToolResult(claim_task(task_id))),
        ToolSpec("complete_task", "Complete an in-progress task.",
                 {"type": "object", "properties": {"task_id": {"type": "string"}},
                  "required": ["task_id"]},
                 lambda task_id: ToolResult(complete_task(task_id))),
    ]
