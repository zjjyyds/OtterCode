from __future__ import annotations
from ottercode.core.config import Config
from ottercode.api.sessions import SessionManager
from ottercode.llm.base import Response, Block


class ScriptedClient:
    def __init__(self, turns):
        self.turns = list(turns)
    def create(self, messages, system, tools):
        return self.turns.pop(0)


def _text(t):
    return Response(content=[Block(type="text", text=t, tool_call=None)],
                    stop_reason="end_turn", tool_calls=[])


def test_create_and_get_session(monkeypatch):
    monkeypatch.setattr("ottercode.llm.registry.make_client",
                        lambda c: ScriptedClient([_text("hi")]))
    mgr = SessionManager()
    sid = mgr.create(Config(llm_backend="anthropic", model="m"))
    assert isinstance(sid, str)
    assert sid in mgr.list()
    s = mgr.get(sid)
    assert s.id == sid


def test_get_missing_raises():
    mgr = SessionManager()
    try:
        mgr.get("nope")
        assert False, "expected KeyError"
    except KeyError:
        pass


def test_send_streams_events_and_records_history(monkeypatch):
    monkeypatch.setattr("ottercode.llm.registry.make_client",
                        lambda c: ScriptedClient([_text("hello there")]))
    mgr = SessionManager()
    sid = mgr.create(Config(llm_backend="anthropic", model="m"))
    s = mgr.get(sid)
    events = s.send("greet me")
    types = [e.type for e in events]
    assert "assistant" in types
    assert types[-1] == "done"
    # history has user + assistant
    assert s.messages[0]["role"] == "user"
    assert s.messages[0]["content"] == "greet me"
    assert s.messages[-1]["role"] == "assistant"


def test_send_multi_turn_keeps_history(monkeypatch):
    monkeypatch.setattr("ottercode.llm.registry.make_client",
                        lambda c: ScriptedClient([_text("one"), _text("two")]))
    mgr = SessionManager()
    sid = mgr.create(Config(llm_backend="anthropic", model="m"))
    s = mgr.get(sid)
    s.send("first")
    s.send("second")
    # 2 user turns + 2 assistant turns
    assert len(s.messages) == 4