from __future__ import annotations
import sys
from typing import Callable
from ottercode.core.tools import Registry, ToolResult


class AgentLoop:
    """The immutable agent core: call LLM, dispatch tools, feed results back.

    Mechanisms attach via pre_turn (before each LLM call) and post_turn
    (after each assistant turn) hooks, pre_tool_use / post_tool_use (around
    each tool dispatch), or an llm_call_wrapper (around the LLM call), or by
    registering tools. The loop control flow never changes.
    """

    def __init__(self, client, registry: Registry, system: str,
                 pre_turn: Callable[[list], None] | None = None,
                 post_turn: Callable | None = None,
                 pre_tool_use: Callable | None = None,
                 post_tool_use: Callable | None = None,
                 llm_call_wrapper: Callable | None = None,
                 max_turns: int = 50):
        self.client = client
        self.registry = registry
        self.system = system
        self.pre_turn = pre_turn
        self.post_turn = post_turn
        self.pre_tool_use = pre_tool_use
        self.post_tool_use = post_tool_use
        self.llm_call_wrapper = llm_call_wrapper
        self.max_turns = max_turns

    def run(self, messages: list) -> list:
        for _ in range(self.max_turns):
            if self.pre_turn:
                try:
                    self.pre_turn(messages)
                except Exception as e:
                    print(f"[warn] pre_turn hook failed: {e}", file=sys.stderr)

            def call_fn(msgs):
                return self.client.create(msgs, self.system, self.registry.specs())

            if self.llm_call_wrapper:
                try:
                    response = self.llm_call_wrapper(call_fn, messages)
                except Exception as e:
                    print(f"[warn] llm_call_wrapper hook failed: {e}", file=sys.stderr)
                    response = call_fn(messages)
            else:
                response = call_fn(messages)

            content = self._assistant_content(response)
            messages.append({"role": "assistant", "content": content})

            if self.post_turn:
                try:
                    self.post_turn(response, messages)
                except Exception as e:
                    print(f"[warn] post_turn hook failed: {e}", file=sys.stderr)

            if response.stop_reason != "tool_use" or not response.tool_calls:
                return messages

            results = []
            for tc in response.tool_calls:
                denied = None
                if self.pre_tool_use:
                    try:
                        denied = self.pre_tool_use(tc)
                    except Exception as e:
                        print(f"[warn] pre_tool_use hook failed: {e}", file=sys.stderr)
                        denied = None
                if denied is not None:
                    result = ToolResult(denied, is_error=True)
                else:
                    result = self.registry.dispatch(tc.name, tc.input)
                if self.post_tool_use:
                    try:
                        self.post_tool_use(tc, result)
                    except Exception as e:
                        print(f"[warn] post_tool_use hook failed: {e}", file=sys.stderr)
                results.append({"type": "tool_result",
                                "tool_use_id": tc.id,
                                "content": result.content,
                                "is_error": result.is_error})
            messages.append({"role": "user", "content": results})
        return messages

    @staticmethod
    def _assistant_content(response) -> list:
        blocks = []
        for b in response.content:
            if b.type == "text":
                blocks.append({"type": "text", "text": b.text})
            elif b.type == "tool_use":
                blocks.append({"type": "tool_use", "id": b.tool_call.id,
                               "name": b.tool_call.name, "input": b.tool_call.input})
        return blocks
