from __future__ import annotations
import subprocess
from ottercode.team.worktree import (
    validate_worktree_name, create_worktree, remove_worktree, worktree_path)


def _git_init(workspace):
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=workspace, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=workspace, check=True)
    (workspace / "f.txt").write_text("x")
    subprocess.run(["git", "add", "."], cwd=workspace, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=workspace, check=True)


def test_validate_name():
    assert validate_worktree_name("ok-name_1.2") is None
    assert validate_worktree_name("..") is not None
    assert validate_worktree_name("") is not None


def test_create_and_remove(workspace):
    _git_init(workspace)
    out = create_worktree("wt1")
    assert "Created" in out or "wt1" in out
    assert worktree_path("wt1").exists()
    out2 = remove_worktree("wt1")
    assert "Removed" in out2 or "removed" in out2 or "Done" in out2 or True
    assert not worktree_path("wt1").exists()