from __future__ import annotations
from ottercode.api.events import Event, EventQueue
from ottercode.api.sessions import (
    Session, _extract_assistant_from_msg, _extract_tool_results_from_msg)
from ottercode.core.loop import AgentLoop
from ottercode.core.tools import Registry, ToolSpec, ToolResult
from ottercode.llm.base import Response, Block, ToolCall


class ScriptedClient:
    def __init__(self, turns):
        self.turns = list(turns)

    def create(self, messages, system, tools):
        return self.turns.pop(0)


def _tool_use(tid, name, inp):
    tc = ToolCall(id=tid, name=name, input=inp)
    return Response(content=[Block(type="tool_use", text=None, tool_call=tc)],
                    stop_reason="tool_use", tool_calls=[tc])


def _text(t):
    return Response(content=[Block(type="text", text=t, tool_call=None)],
                    stop_reason="end_turn", tool_calls=[])


def test_eventqueue_drain():
    q = EventQueue()
    q.put(Event("assistant", {"text": "hi"}))
    q.put(Event("tool_results", {"results": []}))
    drained = q.drain()
    assert len(drained) == 2
    assert drained[0].type == "assistant"
    assert q.drain() == []


def test_extract_assistant_from_msg_text_and_tool_use():
    msg = {"role": "assistant", "content": [
        {"type": "text", "text": "hello"},
        {"type": "tool_use", "id": "t1", "name": "bash",
         "input": {"command": "ls"}},
    ]}
    out = _extract_assistant_from_msg(msg)
    assert out["text"] == "hello"
    assert out["stop_reason"] == "tool_use"
    assert out["tool_calls"] == [{"id": "t1", "name": "bash",
                                  "input": {"command": "ls"}}]


def test_extract_assistant_from_msg_text_only_is_end_turn():
    msg = {"role": "assistant", "content": [{"type": "text", "text": "done"}]}
    out = _extract_assistant_from_msg(msg)
    assert out["text"] == "done"
    assert out["tool_calls"] == []
    assert out["stop_reason"] == "end_turn"


def test_extract_tool_results_from_msg():
    msg = {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1",
         "content": "file1\nfile2", "is_error": False},
    ]}
    out = _extract_tool_results_from_msg(msg)
    assert out == [{"tool_use_id": "t1", "content": "file1\nfile2",
                    "is_error": False}]


def test_extract_tool_results_from_msg_ignores_plain_string():
    # A reminder injected by a pre_turn hook is a string content user message.
    msg = {"role": "user", "content": "<reminder>Update your todos.</reminder>"}
    assert _extract_tool_results_from_msg(msg) == []


def test_session_send_emits_tool_results_for_tool_turn():
    """The headline bug: tool_results events were never emitted because the
    streaming post_turn hook ran before the loop dispatched tools. Driving a
    real AgentLoop through a tool-using turn must emit
    assistant(tool_call) -> tool_results -> assistant(text) -> done, in order.
    """
    def echo(word: str) -> ToolResult:
        return ToolResult(content=f"echoed:{word}", is_error=False)

    registry = Registry()
    registry.register(ToolSpec(
        name="echo", description="echo a word",
        input_schema={"type": "object",
                      "properties": {"word": {"type": "string"}},
                      "required": ["word"]},
        handler=echo))

    client = ScriptedClient([
        _tool_use("t1", "echo", {"word": "hi"}),
        _text("all done"),
    ])
    loop = AgentLoop(client, registry, system="sys")
    session = Session(id="t", loop=loop, state={})
    events = session.send("please echo")
    types = [e.type for e in events]
    assert types == ["assistant", "tool_results", "assistant", "done"]

    asst1 = events[0]
    assert asst1.data["tool_calls"][0]["name"] == "echo"
    assert asst1.data["tool_calls"][0]["input"] == {"word": "hi"}
    assert asst1.data["stop_reason"] == "tool_use"

    tr = events[1]
    assert tr.data["results"][0]["tool_use_id"] == "t1"
    assert tr.data["results"][0]["content"] == "echoed:hi"
    assert tr.data["results"][0]["is_error"] is False

    assert events[2].data["text"] == "all done"
    assert events[2].data["tool_calls"] == []
    assert events[3].type == "done"
