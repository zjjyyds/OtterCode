from __future__ import annotations
from ottercode.planning.subagent import spawn_subagent, subagent_spec
from ottercode.core.tools import Registry
from ottercode.llm.base import Response, Block


class OneShotClient:
    def __init__(self, text):
        self.text = text
        self.calls = 0
    def create(self, messages, system, tools):
        self.calls += 1
        return Response(content=[Block(type="text", text=self.text, tool_call=None)],
                        stop_reason="end_turn", tool_calls=[])


def test_spawn_returns_final_text(workspace):
    client = OneShotClient("sub result")
    out = spawn_subagent("do thing", client,
                         registry_factory=lambda: Registry(),
                         system="sub-sys")
    assert out == "sub result"
    assert client.calls == 1


def test_subagent_spec_dispatches(workspace):
    client = OneShotClient("ok")
    spec = subagent_spec(client, lambda: Registry(), "sub-sys")
    result = spec.handler(description="x")
    assert "ok" in result.content
