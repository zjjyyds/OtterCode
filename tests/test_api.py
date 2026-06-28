from __future__ import annotations
import json
import httpx
from ottercode.api.server import create_app
from ottercode.llm.base import Response, Block


class ScriptedClient:
    def __init__(self, turns):
        self.turns = list(turns)
    def create(self, messages, system, tools):
        return self.turns.pop(0)


def _text(t):
    return Response(content=[Block(type="text", text=t, tool_call=None)],
                    stop_reason="end_turn", tool_calls=[])


def _tool_use(tid, name, inp):
    from ottercode.llm.base import ToolCall
    tc = ToolCall(id=tid, name=name, input=inp)
    return Response(content=[Block(type="tool_use", text=None, tool_call=tc)],
                    stop_reason="tool_use", tool_calls=[tc])


def _client(monkeypatch, turns):
    monkeypatch.setattr("ottercode.llm.registry.make_client",
                        lambda c: ScriptedClient(turns))
    transport = httpx.ASGITransport(app=create_app())
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def test_create_and_list_sessions(monkeypatch):
    import asyncio
    async def run():
        async with _client(monkeypatch, [_text("hi")]) as c:
            r = await c.post("/sessions")
            assert r.status_code == 200
            sid = r.json()["session_id"]
            r2 = await c.get("/sessions")
            assert sid in r2.json()["sessions"]
    asyncio.run(run())


def test_message_stream_returns_sse_events(monkeypatch):
    import asyncio
    async def run():
        async with _client(monkeypatch, [_text("hello there")]) as c:
            sid = (await c.post("/sessions")).json()["session_id"]
            r = await c.post(f"/sessions/{sid}/messages", json={"content": "greet me"})
            assert r.status_code == 200
            assert "text/event-stream" in r.headers["content-type"]
            body = r.text
            assert "data:" in body
            assert "assistant" in body
            assert "done" in body
    asyncio.run(run())


def test_unknown_session_returns_404(monkeypatch):
    import asyncio
    async def run():
        async with _client(monkeypatch, []) as c:
            r = await c.post("/sessions/nope/messages", json={"content": "x"})
            assert r.status_code == 404
    asyncio.run(run())


def test_message_stream_emits_tool_results_for_tool_turn(monkeypatch, workspace):
    """End-to-end: a tool-using conversation through the SSE endpoint must
    surface tool_results events (the bug fixed in Session.send). Before the
    fix, the streaming post_turn hook ran before tool dispatch, so
    tool_results were never emitted and the web UI's result branch never fired.
    """
    import asyncio
    turns = [
        _tool_use("t1", "bash", {"command": "echo sse-result"}),
        _text("all done"),
    ]

    async def run():
        async with _client(monkeypatch, turns) as c:
            sid = (await c.post("/sessions")).json()["session_id"]
            r = await c.post(f"/sessions/{sid}/messages",
                             json={"content": "run it"})
            assert r.status_code == 200
            assert "text/event-stream" in r.headers["content-type"]
            body = r.text
            # assistant event carries the bash tool_call
            assert '"type": "assistant"' in body
            assert "bash" in body
            # tool_results event carries the echoed result content
            assert '"type": "tool_results"' in body
            tr_line = next(l for l in body.splitlines()
                           if '"tool_results"' in l)
            assert "sse-result" in tr_line
            # done event present and ordered after tool_results
            assert '"type": "done"' in body
            assert body.index('"type": "assistant"') < body.index('"type": "tool_results"')
            assert body.index('"type": "tool_results"') < body.index('"type": "done"')
    asyncio.run(run())


def test_index_page_served(monkeypatch):
    import asyncio
    async def run():
        async with _client(monkeypatch, []) as c:
            r = await c.get("/")
            assert r.status_code == 200
            assert "<html" in r.text.lower()
            r2 = await c.get("/static/app.js")
            assert r2.status_code == 200
            assert "ensureSession" in r2.text
    asyncio.run(run())


def test_tasks_endpoint(monkeypatch, workspace):
    from ottercode.persistence.tasks import create_task
    t = create_task("do thing", "desc")
    import asyncio
    async def run():
        async with _client(monkeypatch, []) as c:
            r = await c.get("/tasks")
            assert r.status_code == 200
            tasks = r.json()["tasks"]
            assert any(tk["id"] == t.id for tk in tasks)
    asyncio.run(run())
