from __future__ import annotations
from ottercode.llm.base import Response, Block, ToolCall


class AnthropicLLM:
    def __init__(self, model: str):
        self.model = model
        self._client = None

    def _ensure_client(self):
        if self._client is None:
            import os
            from anthropic import Anthropic
            self._client = Anthropic(base_url=os.getenv("ANTHROPIC_BASE_URL") or None)
        return self._client

    def create(self, messages, system, tools) -> Response:
        client = self._ensure_client()
        response = client.messages.create(
            model=self.model, system=system,
            messages=messages, tools=tools or None, max_tokens=8000)
        blocks = []
        tool_calls = []
        for b in response.content:
            if b.type == "text":
                blocks.append(Block(type="text", text=b.text, tool_call=None))
            elif b.type == "tool_use":
                tc = ToolCall(id=b.id, name=b.name, input=dict(b.input))
                blocks.append(Block(type="tool_use", text=None, tool_call=tc))
                tool_calls.append(tc)
        return Response(content=blocks, stop_reason=response.stop_reason,
                        tool_calls=tool_calls)
