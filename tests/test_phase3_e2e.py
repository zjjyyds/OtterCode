from __future__ import annotations
from ottercode.core.config import Config
from ottercode.cli.app import build_agent
from ottercode.llm.base import Response, Block, ToolCall


class ScriptedClient:
    def __init__(self, turns):
        self.turns = list(turns)
    def create(self, messages, system, tools):
        return self.turns.pop(0)


def _text(t):
    return Response(content=[Block(type="text", text=t, tool_call=None)],
                    stop_reason="end_turn", tool_calls=[])


def _tool(name, inp, tid="t1"):
    tc = ToolCall(id=tid, name=name, input=inp)
    return Response(content=[Block(type="tool_use", text=None, tool_call=tc)],
                    stop_reason="tool_use", tool_calls=[tc])


def test_permissions_block_dangerous_bash(monkeypatch, workspace):
    monkeypatch.setattr("ottercode.llm.registry.make_client",
                        lambda c: ScriptedClient([
                            _tool("bash", {"command": "rm -rf /"}), _text("done")]))
    cfg = Config(llm_backend="anthropic", model="m",
                 enable_permissions=True, enable_hooks=True)
    loop, state = build_agent(cfg)
    msgs = [{"role": "user", "content": "rm everything"}]
    loop.run(msgs)
    # the dangerous bash was denied: a tool_result with is_error
    denied = [m for m in msgs if m["role"] == "user" and isinstance(m["content"], list)]
    assert denied and denied[-1]["content"][0]["is_error"] is True


def test_mcp_tool_registered_when_enabled(monkeypatch, workspace):
    monkeypatch.setattr("ottercode.llm.registry.make_client",
                        lambda c: ScriptedClient([_text("hi")]))
    cfg = Config(llm_backend="anthropic", model="m", enable_mcp=True)
    loop, state = build_agent(cfg)
    names = {s["name"] for s in loop.registry.specs()}
    assert "connect_mcp" in names


def test_mcp_connect_then_dispatch_via_loop(monkeypatch, workspace):
    # Live path: dispatching connect_mcp assembles the mock server's tools into
    # the live registry, so a subsequent mcp__docs__search dispatch returns the
    # mock result.
    monkeypatch.setattr("ottercode.llm.registry.make_client",
                        lambda c: ScriptedClient([
                            _tool("connect_mcp", {"server": "docs"}, tid="t1"),
                            _tool("mcp__docs__search", {"query": "python"}, tid="t2"),
                            _text("done")]))
    cfg = Config(llm_backend="anthropic", model="m", enable_mcp=True,
                 enable_planning=False, enable_persistence=False,
                 enable_team=False, enable_compact=False)
    loop, state = build_agent(cfg)
    msgs = [{"role": "user", "content": "search docs"}]
    loop.run(msgs)
    contents = []
    for m in msgs:
        if m["role"] == "user" and isinstance(m["content"], list):
            for item in m["content"]:
                if isinstance(item, dict) and item.get("type") == "tool_result":
                    contents.append(item["content"])
    assert "docs results for python" in contents


def test_cron_tools_registered_when_enabled(monkeypatch, workspace):
    monkeypatch.setattr("ottercode.llm.registry.make_client",
                        lambda c: ScriptedClient([_text("hi")]))
    cfg = Config(llm_backend="anthropic", model="m", enable_cron=True)
    loop, state = build_agent(cfg)
    names = {s["name"] for s in loop.registry.specs()}
    assert "schedule_cron" in names


def test_phase12_still_works_with_no_phase3_flags(monkeypatch, workspace):
    """Zero Phase-3 flags → behavior identical to Phase 1/2."""
    monkeypatch.setattr("ottercode.llm.registry.make_client",
                        lambda c: ScriptedClient([
                            _tool("write_file", {"path": "a.txt", "content": "x"}, tid="t1"),
                            _text("done")]))
    loop, state = build_agent(Config(llm_backend="anthropic", model="m"))
    msgs = [{"role": "user", "content": "write a.txt"}]
    loop.run(msgs)
    assert (workspace / "a.txt").read_text() == "x"


def test_system_prompt_preserves_planning_context(monkeypatch, workspace):
    # Enabling enable_system_prompt must not discard the planning/skills context
    # accumulated in system_parts (e.g. the "use todo_write to plan" guidance).
    monkeypatch.setattr("ottercode.llm.registry.make_client",
                        lambda c: ScriptedClient([_text("hi")]))
    cfg = Config(llm_backend="anthropic", model="m",
                 enable_system_prompt=True, enable_planning=True,
                 enable_persistence=False, enable_team=False, enable_compact=False)
    loop, state = build_agent(cfg)
    assert "todo_write" in loop.system
