from __future__ import annotations
from ottercode.llm.openai_compat import OpenAILLM


class FakeOpenAI:
    def __init__(self, resp):
        self.resp = resp
        self.captured = None
    @property
    def chat(self):
        outer = self
        class _C:
            @property
            def completions(self):
                class _M:
                    def create(self, **kw):
                        outer.captured = kw
                        return outer.resp
                return _M()
        return _C()


def _resp(text="hi", tool=None):
    msg = {"content": text, "role": "assistant"}
    if tool:
        msg["tool_calls"] = [{"id": "t1", "type": "function",
                              "function": {"name": tool["name"],
                                           "arguments": '{"command": "ls"}'}}]
    class R:
        pass
    r = R()
    r.choices = [type("C", (), {"message": type("M", (), msg)()})()]
    r.message = r.choices[0].message
    return r


def test_text_response(workspace, monkeypatch):
    fake = FakeOpenAI(_resp("hello"))
    llm = OpenAILLM(model="m")
    monkeypatch.setattr(llm, "_client", fake)
    out = llm.create([{"role": "user", "content": "hi"}], "sys", [])
    assert out.content[0].text == "hello"
    assert out.tool_calls == []


def test_tool_response(workspace, monkeypatch):
    fake = FakeOpenAI(_resp(None, tool={"name": "bash"}))
    llm = OpenAILLM(model="m")
    monkeypatch.setattr(llm, "_client", fake)
    out = llm.create([{"role": "user", "content": "x"}], "sys",
                     [{"name": "bash", "description": "d", "input_schema": {"type": "object"}}])
    assert out.tool_calls[0].name == "bash"
    assert out.tool_calls[0].input["command"] == "ls"
    # tools converted to function shape
    assert fake.captured["tools"][0]["type"] == "function"
