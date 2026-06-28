from __future__ import annotations
from dataclasses import dataclass
from typing import Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class Block:
    """A single content block of an assistant turn.

    type is "text" or "tool_use". Exactly one of text/tool_call is set.
    """
    type: str
    text: str | None
    tool_call: ToolCall | None


@dataclass
class Response:
    content: list[Block]
    stop_reason: str
    tool_calls: list[ToolCall]


class LLMClient(Protocol):
    def create(self, messages: list, system: str, tools: list) -> Response:
        ...
