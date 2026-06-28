from __future__ import annotations
from ottercode.llm.anthropic import AnthropicLLM


class FakeAnthropic:
    def __init__(self, resp):
        self.resp = resp
        self.captured = None
    @property
    def messages(self):
        outer = self
        class _M:
            def create(self, **kw):
                outer.captured = kw
                return outer.resp
        return _M()


def _resp(text="hi", stop="end_turn", tool=None):
    class B:
        pass
    blocks = []
    if text:
        b = B(); b.type = "text"; b.text = text; blocks.append(b)
    if tool:
        b = B(); b.type = "tool_use"; b.id = "t1"; b.name = tool["name"]; b.input = tool["input"]; blocks.append(b)
    class R:
        pass
    r = R(); r.content = blocks; r.stop_reason = stop
    return r


def test_text_response(workspace, monkeypatch):
    fake = FakeAnthropic(_resp("hello", "end_turn"))
    llm = AnthropicLLM(model="m")
    monkeypatch.setattr(llm, "_client", fake)
    out = llm.create([{"role": "user", "content": "hi"}], "sys", [])
    assert out.stop_reason == "end_turn"
    assert out.content[0].text == "hello"
    assert out.tool_calls == []


def test_tool_use_response(workspace, monkeypatch):
    fake = FakeAnthropic(_resp(None, "tool_use", tool={"name": "bash", "input": {"command": "ls"}}))
    llm = AnthropicLLM(model="m")
    monkeypatch.setattr(llm, "_client", fake)
    out = llm.create([{"role": "user", "content": "x"}], "sys", [{"name": "bash"}])
    assert out.stop_reason == "tool_use"
    assert out.tool_calls[0].name == "bash"
    assert out.tool_calls[0].input["command"] == "ls"
    # captured tools passed through
    assert fake.captured["tools"] == [{"name": "bash"}]
