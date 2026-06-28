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
