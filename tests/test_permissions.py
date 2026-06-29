from __future__ import annotations
from ottercode.permissions import PermissionChecker
from ottercode.llm.base import ToolCall


def test_deny_list_blocks_dangerous_bash(workspace):
    pc = PermissionChecker()
    assert pc.check("bash", {"command": "rm -rf /"}) is not None
    assert pc.check("bash", {"command": "sudo apt install x"}) is not None


def test_allows_safe_bash(workspace):
    pc = PermissionChecker()
    assert pc.check("bash", {"command": "ls -la"}) is None


def test_write_escape_blocked(workspace):
    pc = PermissionChecker()
    reason = pc.check("write_file", {"path": "../../etc/passwd", "content": "x"})
    assert reason is not None
    assert "workspace" in reason.lower() or "escape" in reason.lower()


def test_write_inside_workspace_allowed(workspace):
    pc = PermissionChecker()
    assert pc.check("write_file", {"path": "notes.txt", "content": "x"}) is None


def test_as_pre_tool_use_closure(workspace):
    pc = PermissionChecker()
    hook = pc.as_pre_tool_use()
    assert hook(ToolCall(id="1", name="bash", input={"command": "rm -rf /"})) is not None
    assert hook(ToolCall(id="2", name="bash", input={"command": "ls"})) is None


def test_deny_list_blocks_double_space_bypass(workspace):
    # Extra whitespace runs must not bypass the deny list (e.g. "rm  -rf /").
    pc = PermissionChecker()
    assert pc.check("bash", {"command": "rm  -rf /"}) is not None
    assert pc.check("bash", {"command": "sudo  rm  -rf  /"}) is not None
    # safe commands with irregular spacing still allowed
    assert pc.check("bash", {"command": "ls   -la"}) is None