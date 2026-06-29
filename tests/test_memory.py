from __future__ import annotations
from ottercode.context import memory as mem
from ottercode.llm.base import Response, Block


class StubClient:
    """Returns canned text; used for extract/select LLM calls."""
    def __init__(self, text):
        self.text = text
    def create(self, messages, system, tools):
        return Response(content=[Block(type="text", text=self.text, tool_call=None)],
                        stop_reason="end_turn", tool_calls=[])


def test_write_read_index(workspace):
    mem.write_memory_file("likes-python", "user", "user prefers python", "The user likes Python 3.")
    idx = mem.read_memory_index()
    assert "likes-python" in idx
    assert "user prefers python" in idx
    body = mem.read_memory_file("likes-python")
    assert "The user likes Python 3." in body


def test_load_memories_returns_empty_when_none(workspace):
    out = mem.load_memories([{"role": "user", "content": "hi"}], StubClient(""))
    assert out == ""


def test_load_memories_includes_written(workspace):
    mem.write_memory_file("likes-python", "user", "user prefers python", "Loves Python.")
    # client returns the filename to select (the selection LLM path)
    out = mem.load_memories([{"role": "user", "content": "python help"}],
                            StubClient("[\"likes-python\"]"))
    assert "Loves Python." in out
    assert "<relevant_memories>" in out


def test_extract_memories_writes_file(workspace):
    # client returns a JSON array of memory dicts
    payload = '[{"name": "pref-go", "type": "user", "description": "likes go", "body": "User likes Go."}]'
    msgs = [{"role": "user", "content": "I like Go"}]
    mem.extract_memories(msgs, StubClient(payload))
    assert mem.read_memory_file("pref-go") is not None
    assert "User likes Go." in mem.read_memory_file("pref-go")


def test_make_pre_turn_prepends_memories(workspace):
    mem.write_memory_file("likes-python", "user", "d", "Loves Python.")
    pre = mem.make_pre_turn(StubClient("[\"likes-python\"]"))
    msgs = [{"role": "user", "content": "help"}]
    pre(msgs)
    assert "<relevant_memories>" in msgs[-1]["content"]
