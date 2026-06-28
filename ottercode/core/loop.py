from __future__ import annotations
import sys
from typing import Callable
from ottercode.core.tools import Registry


class AgentLoop:
    """The immutable agent core: call LLM, dispatch tools, feed results back.

    Mechanisms attach via pre_turn (before each LLM call) and post_turn
    (after each assistant turn) hooks, or by registering tools. The loop
    body never changes.
    """

    def __init__(self, client, registry: Registry, system: str,
                 pre_turn: Callable[[list], None] | None = None,
                 post_turn: Callable | None = None,
                 max_turns: int = 50):
        self.client = client
        self.registry = registry
        self.system = system
        self.pre_turn = pre_turn
        self.post_turn = post_turn
        self.max_turns = max_turns

    def run(self, messages: list) -> list:
        for _ in range(self.max_turns):
            if self.pre_turn:
                try:
                    self.pre_turn(messages)
                except Exception as e:
                    print(f"[warn] pre_turn hook failed: {e}", file=sys.stderr)
            response = self.client.create(
                messages, self.system, self.registry.specs())

            # Build the assistant turn in plain dict form.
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
                result = self.registry.dispatch(tc.name, tc.input)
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
