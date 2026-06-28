from __future__ import annotations
from ottercode.llm.base import LLMClient, Response, ToolCall, Block


def test_protocol_is_importable():
    # A trivial concrete client satisfies the structural protocol.
    class Fake(LLMClient):
        def create(self, messages, system, tools):
            return Response(content=[Block(type="text", text="hi", tool_call=None)],
                            stop_reason="end_turn", tool_calls=[])
    assert Fake().create([], "s", []).content[0].text == "hi"


def test_tool_call_dataclass():
    tc = ToolCall(id="t1", name="bash", input={"command": "ls"})
    assert tc.input["command"] == "ls"
