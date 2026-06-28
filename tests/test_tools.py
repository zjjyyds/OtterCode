from __future__ import annotations
import pytest
from ottercode.core.tools import Registry, ToolSpec, ToolResult, safe_path
from ottercode.core.builtin import run_bash, run_write, run_read


def test_safe_path_confines(workspace):
    with pytest.raises(ValueError):
        safe_path("../../etc/passwd")


def test_run_write_and_read(workspace):
    assert "Wrote" in run_write("a.txt", "hello world")
    assert run_read("a.txt") == "hello world"


def test_run_bash_runs(workspace):
    out = run_bash("echo hi")
    assert "hi" in out


def test_run_bash_blocks_dangerous():
    assert "blocked" in run_bash("rm -rf /").lower()


def test_registry_dispatch(workspace):
    reg = Registry()
    reg.register(ToolSpec("echo", "echo", {"type": "object"}, lambda **x: ToolResult(str(x))))
    result = reg.dispatch("echo", {"v": 1})
    assert result.content == "{'v': 1}"
    assert not result.is_error


def test_registry_unknown_tool():
    reg = Registry()
    result = reg.dispatch("nope", {})
    assert result.is_error
    assert "Unknown" in result.content


def test_registry_catches_handler_exception():
    reg = Registry()
    def boom(**x):
        raise RuntimeError("kaboom")
    reg.register(ToolSpec("boom", "b", {"type": "object"}, boom))
    result = reg.dispatch("boom", {})
    assert result.is_error
    assert "kaboom" in result.content
