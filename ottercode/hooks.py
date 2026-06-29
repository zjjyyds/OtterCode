from __future__ import annotations

EVENTS = ("PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop")


class HookBus:
    """An event bus for tool-call and lifecycle hooks.

    trigger returns the first non-None callback result (a PreToolUse hook
    returning a string denies the tool call); None means no objection.
    """

    def __init__(self):
        self._hooks: dict[str, list] = {e: [] for e in EVENTS}

    def register(self, event: str, callback) -> None:
        self._hooks.setdefault(event, []).append(callback)

    def trigger(self, event: str, *args):
        for cb in self._hooks.get(event, []):
            result = cb(*args)
            if result is not None:
                return result
        return None

    def as_pre_tool_use(self):
        def pre_tool_use(tool_call):
            return self.trigger("PreToolUse", tool_call)
        return pre_tool_use

    def as_post_tool_use(self):
        def post_tool_use(tool_call, result):
            return self.trigger("PostToolUse", tool_call, result)
        return post_tool_use