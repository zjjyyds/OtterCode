from __future__ import annotations
import uuid
from dataclasses import dataclass, field
from ottercode.core.config import Config
from ottercode.cli.app import build_agent
from ottercode.api.events import EventQueue, Event, make_streaming_hook


@dataclass
class Session:
    id: str
    loop: object
    state: dict
    messages: list = field(default_factory=list)
    queue: EventQueue = field(default_factory=EventQueue)

    def send(self, user_text: str) -> list:
        """Append the user turn, run the loop, return all streamed events."""
        self.messages.append({"role": "user", "content": user_text})
        self.loop.run(self.messages)
        self.queue.put(Event("done", {}))
        return self.queue.drain()


class SessionManager:
    def __init__(self):
        self._sessions: dict[str, Session] = {}

    def create(self, config: "Config | None" = None) -> str:
        cfg = config or Config()
        loop, state = build_agent(cfg)
        sid = uuid.uuid4().hex[:12]
        session = Session(id=sid, loop=loop, state=state)
        # Wrap the loop's existing post_turn with the streaming hook so every
        # assistant turn + tool result is emitted into the session queue. The
        # loop body is unchanged — we only rebind its post_turn attribute.
        inner = loop.post_turn
        loop.post_turn = make_streaming_hook(session.queue, inner)
        self._sessions[sid] = session
        return sid

    def get(self, session_id: str) -> Session:
        if session_id not in self._sessions:
            raise KeyError(session_id)
        return self._sessions[session_id]

    def list(self) -> list:
        return list(self._sessions.keys())