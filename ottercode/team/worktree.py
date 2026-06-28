from __future__ import annotations
import re
import subprocess
from pathlib import Path
from ottercode.core.tools import ToolSpec, ToolResult
from ottercode.paths import workdir

WORKTREES_DIR_NAME = ".worktrees"
VALID_WT_NAME = re.compile(r'^[A-Za-z0-9._-]{1,64}$')


def _worktrees_dir() -> Path:
    d = workdir() / WORKTREES_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def worktree_path(name: str) -> Path:
    return _worktrees_dir() / name


def validate_worktree_name(name: str) -> str | None:
    if not name or name in (".", ".."):
        return "Invalid worktree name"
    if not VALID_WT_NAME.match(name):
        return "Invalid worktree name"
    return None


def _git(args: list[str]) -> tuple[bool, str]:
    try:
        r = subprocess.run(["git"] + args, cwd=workdir(), capture_output=True,
                           text=True, timeout=30)
        out = (r.stdout + r.stderr).strip()
        return r.returncode == 0, out
    except Exception as e:
        return False, str(e)


def create_worktree(name: str, task_id: str = "") -> str:
    err = validate_worktree_name(name)
    if err:
        return f"Error: {err}"
    path = worktree_path(name)
    if path.exists():
        return f"Error: worktree {name} already exists"
    ok, out = _git(["worktree", "add", str(path), "-b", f"wt/{name}", "HEAD"])
    if not ok:
        return f"Error: {out}"
    if task_id:
        bind_task_to_worktree(task_id, name)
    return f"Created worktree {name} at {path}"


def _count_changes(path: Path) -> int:
    r = subprocess.run(["git", "status", "--porcelain"], cwd=path,
                       capture_output=True, text=True)
    return len([l for l in r.stdout.splitlines() if l.strip()])


def remove_worktree(name: str, discard_changes: bool = False) -> str:
    err = validate_worktree_name(name)
    if err:
        return f"Error: {err}"
    path = worktree_path(name)
    if not path.exists():
        return f"Error: worktree {name} not found"
    if not discard_changes and _count_changes(path) > 0:
        return f"Error: worktree {name} has uncommitted changes; pass discard_changes=true"
    ok, out = _git(["worktree", "remove", str(path), "--force"])
    if not ok:
        return f"Error: {out}"
    _git(["branch", "-D", f"wt/{name}"])
    return f"Removed worktree {name}"


def keep_worktree(name: str) -> str:
    err = validate_worktree_name(name)
    if err:
        return f"Error: {err}"
    return f"Keeping worktree {name} for review"


def bind_task_to_worktree(task_id: str, worktree_name: str) -> None:
    from ottercode.persistence.tasks import load_task, save_task
    task = load_task(task_id)
    task.worktree = worktree_name
    save_task(task)


def worktree_specs() -> list[ToolSpec]:
    return [
        ToolSpec("create_worktree", "Create an isolated git worktree with its own branch.",
                 {"type": "object",
                  "properties": {"name": {"type": "string"},
                                 "task_id": {"type": "string"}},
                  "required": ["name"]},
                 lambda name, task_id="": ToolResult(create_worktree(name, task_id))),
        ToolSpec("remove_worktree",
                 "Remove a worktree. Refuses if uncommitted changes unless discard_changes=true.",
                 {"type": "object",
                  "properties": {"name": {"type": "string"},
                                 "discard_changes": {"type": "boolean"}},
                  "required": ["name"]},
                 lambda name, discard_changes=False: ToolResult(remove_worktree(name, discard_changes))),
        ToolSpec("keep_worktree", "Keep a worktree for manual review.",
                 {"type": "object", "properties": {"name": {"type": "string"}},
                  "required": ["name"]},
                 lambda name: ToolResult(keep_worktree(name))),
    ]
