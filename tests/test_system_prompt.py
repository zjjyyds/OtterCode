from __future__ import annotations
from ottercode.context.prompt import assemble_system_prompt, get_system_prompt, update_context


def test_assemble_basic_segments(workspace):
    ctx = {"enabled_tools": ["bash", "read_file"], "workspace": str(workspace), "memories": ""}
    prompt = assemble_system_prompt(ctx)
    assert "coding agent" in prompt.lower()
    assert "bash" in prompt
    assert str(workspace) in prompt
    assert "memories" not in prompt.lower()  # no memory section when empty


def test_assemble_includes_memory_when_present(workspace):
    ctx = {"enabled_tools": ["bash"], "workspace": str(workspace), "memories": "- user likes python"}
    prompt = assemble_system_prompt(ctx)
    assert "user likes python" in prompt


def test_get_system_prompt_caches(workspace):
    ctx = {"enabled_tools": ["bash"], "workspace": str(workspace), "memories": ""}
    p1 = get_system_prompt(ctx)
    p2 = get_system_prompt(ctx)
    assert p1 == p2
    # different context → different prompt
    ctx2 = {"enabled_tools": ["bash", "read_file"], "workspace": str(workspace), "memories": ""}
    p3 = get_system_prompt(ctx2)
    assert p3 != p1


def test_update_context_derives_workspace(workspace):
    ctx = {}
    out = update_context(ctx, [])
    assert out["workspace"] == str(workspace)
    assert isinstance(out["enabled_tools"], list)
    assert "memories" in out


def test_assemble_includes_extra_when_present(workspace):
    ctx = {"enabled_tools": ["bash"], "workspace": str(workspace), "memories": "",
           "extra": "Before multi-step tasks, use todo_write to plan."}
    prompt = assemble_system_prompt(ctx)
    assert "todo_write" in prompt
    # extra is appended after the base segments
    assert "Available tools: bash" in prompt


def test_assemble_omits_extra_when_empty(workspace):
    base = {"enabled_tools": ["bash"], "workspace": str(workspace), "memories": ""}
    prompt_without = assemble_system_prompt(dict(base))
    base["extra"] = ""
    prompt_with_empty = assemble_system_prompt(base)
    assert prompt_with_empty == prompt_without