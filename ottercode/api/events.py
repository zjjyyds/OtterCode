from __future__ import annotations
import queue
from dataclasses import dataclass, field


@dataclass
class Event:
    type: str       # "assistant" | "tool_results" | "done" | "error"
    data: dict = field(default_factory=dict)


class EventQueue:
    """A thin thread-safe queue of Events for streaming loop turns to a client."""

    def __init__(self):
        self._q: "queue.Queue[Event]" = queue.Queue()

    def put(self, event: Event) -> None:
        self._q.put(event)

    def drain(self) -> list:
        out = []
        while True:
            try:
                out.append(self._q.get_nowait())
            except queue.Empty:
                break
        return out


def _extract_assistant(response) -> dict:
    text_parts = []
    tool_calls = []
    for b in response.content:
        if b.type == "text" and b.text:
            text_parts.append(b.text)
        elif b.type == "tool_use" and b.tool_call:
            tool_calls.append({"id": b.tool_call.id, "name": b.tool_call.name,
                               "input": b.tool_call.input})
    return {"text": "\n".join(text_parts), "tool_calls": tool_calls,
            "stop_reason": response.stop_reason}


def _extract_tool_results(messages) -> list:
    """Read the tool_result blocks from the last user message (the one the loop
    just appended after dispatch)."""
    if not messages or messages[-1].get("role") != "user":
        return []
    content = messages[-1].get("content")
    if not isinstance(content, list):
        return []
    out = []
    for b in content:
        if isinstance(b, dict) and b.get("type") == "tool_result":
            out.append({"tool_use_id": b.get("tool_use_id"),
                        "content": b.get("content", ""),
                        "is_error": b.get("is_error", False)})
    return out


def make_streaming_hook(event_queue: EventQueue, inner_post_turn=None):
    """Return a post_turn(response, messages) hook that streams events.

    Emits an 'assistant' event on every assistant turn. When the loop followed
    the turn with tool dispatch (a trailing user message of tool_results),
    emits a 'tool_results' event too. Chains inner_post_turn if provided.
    """
    def post_turn(response, messages):
        event_queue.put(Event("assistant", _extract_assistant(response)))
        results = _extract_tool_results(messages)
        if results:
            event_queue.put(Event("tool_results", {"results": results}))
        if inner_post_turn:
            inner_post_turn(response, messages)
    return post_turn