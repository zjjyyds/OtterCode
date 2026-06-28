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


def test_session_manager_honors_env_loaded_config(monkeypatch):
    """OTTER_LLM_BACKEND/OTTER_MODEL must flow through load_config() into the
    session's loop client. Regression: SessionManager.create() used Config()
    bare and nothing called load_config(), so .env settings were ignored."""
    monkeypatch.setenv("OTTER_LLM_BACKEND", "openai")
    monkeypatch.setenv("OTTER_MODEL", "glm-4.6")
    from ottercode.core.config import load_config
    from ottercode.llm.openai_compat import OpenAILLM
    cfg = load_config()
    assert cfg.llm_backend == "openai"
    assert cfg.model == "glm-4.6"
    # default_config flows from SessionManager.__init__ -> create -> build_agent
    mgr = SessionManager(default_config=cfg)
    sid = mgr.create()
    s = mgr.get(sid)
    assert isinstance(s.loop.client, OpenAILLM)
    assert s.loop.client.model == "glm-4.6"


def test_send_emits_error_event_on_loop_failure(monkeypatch):
    """An exception from the loop must surface as an 'error' event (and NOT a
    'done' event) so the SSE stream ends cleanly instead of silently
    truncating after a 200 has been sent."""
    class RaisingClient:
        def create(self, messages, system, tools):
            raise RuntimeError("boom")

    monkeypatch.setattr("ottercode.llm.registry.make_client",
                        lambda c: RaisingClient())
    mgr = SessionManager()
    sid = mgr.create(Config(llm_backend="anthropic", model="m"))
    s = mgr.get(sid)
    events = s.send("anything")
    types = [e.type for e in events]
    assert types[-1] == "error"
    assert "done" not in types
    assert events[-1].data["message"] == "boom"


def test_send_serializes_concurrent_calls_per_session(monkeypatch):
    """The per-session lock must hold for the whole send so concurrent sends
    on one session cannot interleave (correct for a local tool). Verified
    deterministically: while a send is blocked inside the loop, the session
    lock is held and cannot be acquired from outside."""
    import threading
    import time

    gate = threading.Event()

    class GatedClient:
        def create(self, messages, system, tools):
            gate.wait(timeout=5)  # hold the session lock until released
            return _text("ok")

    monkeypatch.setattr("ottercode.llm.registry.make_client",
                        lambda c: GatedClient())
    mgr = SessionManager()
    sid = mgr.create(Config(llm_backend="anthropic", model="m"))
    s = mgr.get(sid)

    t = threading.Thread(target=s.send, args=("hi",))
    t.start()
    # Poll (up to ~2s) until the lock is observed held -- the send acquires it
    # immediately on entry, so this is robust to slow startup.
    held = False
    for _ in range(200):
        if not s._lock.acquire(blocking=False):
            held = True
            break
        s._lock.release()
        time.sleep(0.01)
    assert held, "session lock was never held during send"
    # Release the gated send and let it finish cleanly.
    gate.set()
    t.join(timeout=5)
    assert not t.is_alive()