from __future__ import annotations
from ottercode.core.loop import AgentLoop
from ottercode.core.tools import Registry, ToolSpec, ToolResult
from ottercode.llm.base import Response, Block, ToolCall


class ScriptedClient:
    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0

    def create(self, messages, system, tools):
        self.calls += 1
        return self.turns.pop(0)


def test_loop_returns_text_when_no_tool_use(workspace):
    client = ScriptedClient([
        Response(content=[Block(type="text", text="done", tool_call=None)],
                 stop_reason="end_turn", tool_calls=[])
    ])
    reg = Registry()
    loop = AgentLoop(client, reg, "sys")
    msgs = [{"role": "user", "content": "hi"}]
    loop.run(msgs)
    assert client.calls == 1
    assert msgs[-1]["role"] == "assistant"


def test_loop_executes_tool_then_stops(workspace):
    seen = {}
    def handler(command):
        seen["cmd"] = command
        return ToolResult("ok")
    reg = Registry()
    reg.register(ToolSpec("bash", "b", {"type": "object"}, handler))
    client = ScriptedClient([
        Response(content=[Block(type="tool_use", text=None,
                                 tool_call=ToolCall(id="t1", name="bash",
                                                    input={"command": "ls"}))],
                 stop_reason="tool_use", tool_calls=[ToolCall(id="t1", name="bash", input={"command": "ls"})]),
        Response(content=[Block(type="text", text="all done", tool_call=None)],
                 stop_reason="end_turn", tool_calls=[]),
    ])
    loop = AgentLoop(client, reg, "sys")
    msgs = [{"role": "user", "content": "run ls"}]
    loop.run(msgs)
    assert seen["cmd"] == "ls"
    assert client.calls == 2
    # last assistant turn is the text
    assert msgs[-1]["role"] == "assistant"


def test_pre_turn_hook_runs(workspace):
    calls = []
    client = ScriptedClient([
        Response(content=[Block(type="text", text="hi", tool_call=None)],
                 stop_reason="end_turn", tool_calls=[])
    ])
    loop = AgentLoop(client, Registry(), "sys", pre_turn=lambda m: calls.append(len(m)))
    loop.run([{"role": "user", "content": "x"}])
    assert calls == [1]


def test_hook_exception_does_not_crash_loop(workspace):
    # A hook that raises must not kill loop.run(); the loop continues to the
    # LLM call (messages left as-is) and returns the assistant turn.
    def bad_pre_turn(messages):
        raise RuntimeError("boom")

    client = ScriptedClient([
        Response(content=[Block(type="text", text="final answer", tool_call=None)],
                 stop_reason="end_turn", tool_calls=[])
    ])
    loop = AgentLoop(client, Registry(), "sys", pre_turn=bad_pre_turn)
    msgs = loop.run([{"role": "user", "content": "x"}])
    # loop.run() returned (did not re-raise); final assistant text is present.
    assert msgs[-1]["role"] == "assistant"
    assert msgs[-1]["content"][0]["text"] == "final answer"
