from __future__ import annotations
from ottercode.hooks import HookBus
from ottercode.llm.base import ToolCall
from ottercode.core.tools import ToolResult


def test_register_and_trigger_pretooluse():
    bus = HookBus()
    log = []
    bus.register("PreToolUse", lambda tc: log.append(tc.name) or None)
    result = bus.trigger("PreToolUse", ToolCall(id="1", name="bash", input={"command": "ls"}))
    assert log == ["bash"]
    assert result is None  # no callback denied


def test_trigger_returns_first_non_none():
    bus = HookBus()
    bus.register("PreToolUse", lambda tc: None)
    bus.register("PreToolUse", lambda tc: "denied by second")
    bus.register("PreToolUse", lambda tc: "never reached")
    result = bus.trigger("PreToolUse", ToolCall(id="1", name="bash", input={}))
    assert result == "denied by second"


def test_posttooluse_callbacks_receive_result():
    bus = HookBus()
    seen = []
    bus.register("PostToolUse", lambda tc, res: seen.append((tc.name, res.content)))
    tc = ToolCall(id="1", name="bash", input={})
    res = ToolResult("output", is_error=False)
    bus.trigger("PostToolUse", tc, res)
    assert seen == [("bash", "output")]


def test_as_pre_tool_use_and_post_tool_use_closures():
    bus = HookBus()
    bus.register("PreToolUse", lambda tc: "nope")
    bus.register("PostToolUse", lambda tc, res: None)
    pre = bus.as_pre_tool_use()
    post = bus.as_post_tool_use()
    assert pre(ToolCall(id="1", name="bash", input={})) == "nope"
    post(ToolCall(id="1", name="bash", input={}), ToolResult("x"))  # no error


def test_unknown_event_returns_none():
    bus = HookBus()
    assert bus.trigger("Nonexistent", "arg") is None