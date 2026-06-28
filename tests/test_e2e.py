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
    return Response(
        content=[Block(type="tool_use", text=None,
                       tool_call=ToolCall(id=tid, name=name, input=inp))],
        stop_reason="tool_use",
        tool_calls=[ToolCall(id=tid, name=name, input=inp)])


def test_e2e_plans_writes_completes(workspace, monkeypatch):
    monkeypatch.setattr("ottercode.llm.registry.make_client", lambda c: ScriptedClient([
        _tool("todo_write", {"todos": [{"content": "write file", "status": "in_progress"}]}),  # turn 1
        _tool("write_file", {"path": "out.txt", "content": "hello"}, tid="t2"),                # turn 2
        _tool("todo_write", {"todos": [{"content": "write file", "status": "completed"}]}),    # turn 3
        _text("Done. Wrote out.txt."),                                                         # turn 4
    ]))
    loop, state = build_agent(Config(llm_backend="anthropic", model="m"))
    msgs = [{"role": "user", "content": "Create out.txt with hello"}]
    loop.run(msgs)
    assert (workspace / "out.txt").read_text() == "hello"
    assert state["todo"].current[0]["status"] == "completed"
    # final turn is assistant text
    assert msgs[-1]["role"] == "assistant"
