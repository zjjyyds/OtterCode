from __future__ import annotations
import threading
import uuid
from dataclasses import dataclass, field
from ottercode.core.config import Config
from ottercode.cli.app import build_agent
from ottercode.api.events import EventQueue, Event


def _extract_assistant_from_msg(msg: dict) -> dict:
    """Derive an assistant event payload from a plain-dict assistant message.

    The loop stores assistant turns as
    ``{"role": "assistant", "content": [{"type": "text"|"tool_use", ...}]}``.
    Text blocks are joined; tool_use blocks become
    ``{"id","name","input"}`` tool_calls.
    """
    text_parts = []
    tool_calls = []
    content = msg.get("content")
    if isinstance(content, list):
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and b.get("text"):
                text_parts.append(b["text"])
            elif b.get("type") == "tool_use":
                tool_calls.append({"id": b.get("id"), "name": b.get("name"),
                                   "input": b.get("input", {})})
    return {"text": "\n".join(text_parts), "tool_calls": tool_calls,
            "stop_reason": "tool_use" if tool_calls else "end_turn"}


def _extract_tool_results_from_msg(msg: dict) -> list:
    """Read tool_result blocks from a plain-dict user message.

    Returns ``[{"tool_use_id","content","is_error"}]`` for each tool_result
    block, or ``[]`` if the message carries no tool results (e.g. a plain
    string content or a reminder injected by a pre_turn hook).
    """
    content = msg.get("content")
    if not isinstance(content, list):
        return []
    out = []
    for b in content:
        if isinstance(b, dict) and b.get("type") == "tool_result":
            out.append({"tool_use_id": b.get("tool_use_id"),
                        "content": b.get("content", ""),
                        "is_error": b.get("is_error", False)})
    return out


@dataclass
class Session:
    id: str
    loop: object
    state: dict
    messages: list = field(default_factory=list)
    queue: EventQueue = field(default_factory=EventQueue)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def send(self, user_text: str) -> list:
        """Append the user turn, run the loop, return all streamed events.

        Events are derived by walking the messages the loop appended during
        THIS send, in order. This yields correct interleaving
        (assistant -> tool_results -> assistant -> ...) and is equivalent to
        streaming given events already drain all-at-once. Deriving here
        (rather than from a post_turn hook) is required because the loop calls
        post_turn immediately after appending the assistant turn and BEFORE
        dispatching tools/appending the tool_results user message -- so a
        post_turn hook can never observe the tool_results turn.

        On loop failure an 'error' event is emitted and the stream ends there
        (no 'done'), so an exception after a 200 has been sent surfaces as a
        clean error event instead of a silently truncated stream.

        The whole send is serialized per session via _lock (correct for a
        local tool: the events drain all-at-once into the queue under the
        lock, so concurrent sends on one session cannot interleave).
        """
        with self._lock:
            self.messages.append({"role": "user", "content": user_text})
            start = len(self.messages)  # turns appended during THIS send
            try:
                self.loop.run(self.messages)
                for msg in self.messages[start:]:
                    if msg.get("role") == "assistant":
                        self.queue.put(Event("assistant", _extract_assistant_from_msg(msg)))
                    elif msg.get("role") == "user":
                        results = _extract_tool_results_from_msg(msg)
                        if results:
                            self.queue.put(Event("tool_results", {"results": results}))
            except Exception as e:
                self.queue.put(Event("error", {"message": str(e)}))
                return self.queue.drain()
            self.queue.put(Event("done", {}))
            return self.queue.drain()


class SessionManager:
    def __init__(self, default_config: "Config | None" = None):
        self._sessions: dict[str, Session] = {}
        self._default_config = default_config

    def create(self, config: "Config | None" = None) -> str:
        cfg = config or self._default_config or Config()
        loop, state = build_agent(cfg)
        sid = uuid.uuid4().hex[:12]
        session = Session(id=sid, loop=loop, state=state)
        # The loop's own post_turn (from build_agent) is left intact -- it
        # carries the background-runner hook, which must keep running. Stream
        # events are derived in Session.send from the message history instead.
        self._sessions[sid] = session
        return sid

    def get(self, session_id: str) -> Session:
        if session_id not in self._sessions:
            raise KeyError(session_id)
        return self._sessions[session_id]

    def list(self) -> list:
        return list(self._sessions.keys())
