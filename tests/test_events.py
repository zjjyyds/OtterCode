from __future__ import annotations
from ottercode.api.events import Event, EventQueue, make_streaming_hook
from ottercode.llm.base import Response, Block, ToolCall


def _resp(text=None, tool=None, stop="end_turn"):
    blocks = []
    tcs = []
    if text:
        blocks.append(Block(type="text", text=text, tool_call=None))
    if tool:
        tc = ToolCall(id=tool["id"], name=tool["name"], input=tool["input"])
        blocks.append(Block(type="tool_use", text=None, tool_call=tc))
        tcs.append(tc)
    return Response(content=blocks, stop_reason=stop, tool_calls=tcs)


def test_eventqueue_drain():
    q = EventQueue()
    q.put(Event("assistant", {"text": "hi"}))
    q.put(Event("tool_results", {"results": []}))
    drained = q.drain()
    assert len(drained) == 2
    assert drained[0].type == "assistant"
    assert q.drain() == []


def test_streaming_hook_emits_assistant_event():
    q = EventQueue()
    hook = make_streaming_hook(q)
    response = _resp(text="hello world", stop="end_turn")
    messages = []
    hook(response, messages)
    events = q.drain()
    assert len(events) == 1
    assert events[0].type == "assistant"
    assert events[0].data["text"] == "hello world"
    assert events[0].data["tool_calls"] == []


def test_streaming_hook_emits_tool_use_and_results():
    q = EventQueue()
    hook = make_streaming_hook(q)
    # assistant turn that calls a tool
    response = _resp(tool={"id": "t1", "name": "bash", "input": {"command": "ls"}}, stop="tool_use")
    # messages already has the assistant turn appended by the loop + the tool_result user turn
    messages = [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "bash", "input": {"command": "ls"}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "file1\nfile2", "is_error": False}]},
    ]
    hook(response, messages)
    events = q.drain()
    # assistant event carries the tool_call; tool_results event carries the result
    types = [e.type for e in events]
    assert "assistant" in types
    assert "tool_results" in types
    asst = next(e for e in events if e.type == "assistant")
    assert asst.data["tool_calls"][0]["name"] == "bash"
    results = next(e for e in events if e.type == "tool_results")
    assert results.data["results"][0]["content"] == "file1\nfile2"


def test_streaming_hook_chains_inner_post_turn():
    called = []
    inner = lambda response, messages: called.append("inner")
    q = EventQueue()
    hook = make_streaming_hook(q, inner)
    hook(_resp(text="x"), [])
    assert called == ["inner"]
    assert q.drain()  # streaming event still emitted