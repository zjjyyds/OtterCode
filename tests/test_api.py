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
