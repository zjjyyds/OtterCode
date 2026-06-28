from __future__ import annotations
from ottercode.core.config import Config
from ottercode.cli.app import build_agent
from ottercode.llm.base import Response, Block


class FakeClient:
    def create(self, messages, system, tools):
        return Response(content=[Block(type="text", text="ok", tool_call=None)],
                        stop_reason="end_turn", tool_calls=[])


def test_build_agent_registers_builtins_and_mechanisms(workspace, monkeypatch):
    config = Config(llm_backend="anthropic", model="m")
    from ottercode.llm.registry import make_client
    monkeypatch.setattr("ottercode.llm.registry.make_client", lambda c: FakeClient())
    loop, state = build_agent(config)
    names = {s["name"] for s in loop.registry.specs()}
    assert {"bash", "read_file", "write_file"} <= names
    # planning enabled
    assert "todo_write" in names
    assert "task" in names
    # persistence enabled
    assert "create_task" in names
    # team enabled
    assert "create_worktree" in names
    # loop runs end to end
    msgs = [{"role": "user", "content": "hi"}]
    loop.run(msgs)
    assert msgs[-1]["role"] == "assistant"


def test_build_agent_respects_disabled_mechanisms(workspace, monkeypatch):
    monkeypatch.setattr("ottercode.llm.registry.make_client", lambda c: FakeClient())
    config = Config(llm_backend="anthropic", model="m",
                    enable_planning=False, enable_persistence=False,
                    enable_team=False, enable_compact=False)
    loop, state = build_agent(config)
    names = {s["name"] for s in loop.registry.specs()}
    assert "todo_write" not in names
    assert "create_task" not in names
    assert "create_worktree" not in names
