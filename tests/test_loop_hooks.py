from __future__ import annotations
from ottercode.core.loop import AgentLoop
from ottercode.core.tools import Registry, ToolSpec, ToolResult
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
    tc = ToolCall(id=tid, name=name, input=inp)
    return Response(content=[Block(type="tool_use", text=None, tool_call=tc)],
                    stop_reason="tool_use", tool_calls=[tc])


def test_pre_tool_use_denial_skips_dispatch(workspace):
    seen = []
    def handler(command):
        seen.append(command)
        return ToolResult("ok")
    reg = Registry()
    reg.register(ToolSpec("bash", "b", {"type": "object"}, handler))
    denials = []
    def pre_tool_use(tc):
        denials.append(tc.name)
        return "Permission denied: dangerous"
    client = ScriptedClient([_tool("bash", {"command": "rm -rf x"}), _text("done")])
    loop = AgentLoop(client, reg, "sys", pre_tool_use=pre_tool_use)
    msgs = [{"role": "user", "content": "rm something"}]
    loop.run(msgs)
    # dispatch was skipped: handler never called
    assert seen == []
    # the denial became a tool_result with is_error and the reason
    user_turn = [m for m in msgs if m["role"] == "user" and isinstance(m["content"], list)][-1]
    assert user_turn["content"][0]["is_error"] is True
    assert "Permission denied" in user_turn["content"][0]["content"]


def test_post_tool_use_receives_result(workspace):
    results = []
    def handler(command):
        return ToolResult("ran " + command)
    reg = Registry()
    reg.register(ToolSpec("bash", "b", {"type": "object"}, handler))
    def post_tool_use(tc, result):
        results.append((tc.name, result.content, result.is_error))
    client = ScriptedClient([_tool("bash", {"command": "ls"}), _text("done")])
    loop = AgentLoop(client, reg, "sys", post_tool_use=post_tool_use)
    loop.run([{"role": "user", "content": "ls"}])
    assert results == [("bash", "ran ls", False)]


def test_llm_call_wrapper_wraps_create(workspace):
    calls = []
    class WrappedClient:
        def __init__(self, inner):
            self.inner = inner
        def create(self, messages, system, tools):
            calls.append("create")
            return self.inner.create(messages, system, tools)
    inner = ScriptedClient([_text("hi")])
    client = WrappedClient(inner)
    wrapped = []
    def llm_call_wrapper(call_fn, messages):
        wrapped.append("wrapped")
        return call_fn(messages)
    loop = AgentLoop(client, Registry(), "sys", llm_call_wrapper=llm_call_wrapper)
    loop.run([{"role": "user", "content": "x"}])
    assert wrapped == ["wrapped"]
    assert calls == ["create"]


def test_no_hooks_is_byte_identical_to_phase12(workspace):
    # When all three hooks are None, behavior matches Phase 1/2: a tool turn
    # dispatches normally and the loop stops on the text turn.
    seen = []
    def handler(command):
        seen.append(command)
        return ToolResult("ok")
    reg = Registry()
    reg.register(ToolSpec("bash", "b", {"type": "object"}, handler))
    client = ScriptedClient([_tool("bash", {"command": "ls"}), _text("done")])
    loop = AgentLoop(client, reg, "sys")  # no new hooks
    msgs = [{"role": "user", "content": "ls"}]
    loop.run(msgs)
    assert seen == ["ls"]
    assert msgs[-1]["role"] == "assistant"


def test_pre_tool_use_raising_continues_to_dispatch(workspace):
    # A raising pre_tool_use is treated as "no denial" — the loop proceeds to
    # dispatch the tool and finishes the run rather than crashing.
    seen = []
    def handler(command):
        seen.append(command)
        return ToolResult("ran " + command)
    reg = Registry()
    reg.register(ToolSpec("bash", "b", {"type": "object"}, handler))
    def pre_tool_use(tc):
        raise RuntimeError("pre_tool_use boom")
    client = ScriptedClient([_tool("bash", {"command": "ls"}), _text("done")])
    loop = AgentLoop(client, reg, "sys", pre_tool_use=pre_tool_use)
    loop.run([{"role": "user", "content": "ls"}])
    # dispatch ran despite the raising pre_tool_use
    assert seen == ["ls"]


def test_llm_call_wrapper_raising_falls_back_to_direct_call(workspace):
    # A raising llm_call_wrapper degrades gracefully: the loop falls back to
    # calling the LLM client directly instead of crashing.
    calls = []
    class TrackedClient:
        def create(self, messages, system, tools):
            calls.append("create")
            return _text("hi")
    client = TrackedClient()
    def llm_call_wrapper(call_fn, messages):
        raise RuntimeError("wrapper boom")
    loop = AgentLoop(client, Registry(), "sys", llm_call_wrapper=llm_call_wrapper)
    msgs = [{"role": "user", "content": "x"}]
    loop.run(msgs)
    # fallback path invoked the client directly
    assert calls == ["create"]
    assert msgs[-1]["role"] == "assistant"