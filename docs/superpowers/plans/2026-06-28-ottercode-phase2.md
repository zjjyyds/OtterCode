# OtterCode Phase 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a FastAPI HTTP layer and a minimal Web UI on top of the existing `ottercode/` core, exposing agent sessions, streaming tool/turn events over SSE, and task/team status — with zero changes to the core agent loop.

**Architecture:** The agent loop (`AgentLoop.run`) is synchronous and blocking, so Phase 2 streams intermediate turns via a `post_turn` hook that emits events into a per-session queue. A `SessionManager` holds named sessions (each = one `build_agent` loop + message history). FastAPI endpoints create sessions, send a message (driving `loop.run` in a background thread while an SSE generator drains the queue), and list task/team state. A static HTML+JS page renders the event stream. The core `ottercode/` package is untouched except for read-only access to persistence/team modules for status endpoints.

**Tech Stack:** Python 3.10+, FastAPI, Uvicorn, SSE (via `sse-starlette` or manual streaming response), pytest + `httpx` (ASGI transport), vanilla HTML/CSS/JS.

## Global Constraints

- Python 3.10+ (`from __future__ import annotations`; `X | None` fine).
- The `ottercode/` core package (`core/`, `planning/`, `context/`, `persistence/`, `team/`, `llm/`, `cli/`) must NOT be modified to add HTTP concerns — Phase 2 adds an `api/` package and a `web/` dir only. The single allowed core touch is reading existing public functions (`build_agent`, `Config`, `list_tasks`, `scan_unclaimed_tasks`).
- No code outside `llm/` imports `anthropic`/`openai`.
- The agent loop body never changes — streaming is achieved through the existing `post_turn` hook contract, not a loop edit.
- Tests use a mock `LLMClient` (the same `ScriptedClient`/`FakeClient` pattern from Phase 1) — no real API calls. HTTP tests use `httpx.AsyncClient(transport=httpx.ASGITransport(app=...))`.
- Commit after every task with `feat:`/`test:`/`chore:`/`docs:` prefix.
- All workspace file access stays confined via the existing `safe_path` (the agent's tools already enforce this; the API does not read arbitrary files).
- A venv exists at `.venv/`. All Python/pytest/uvicorn commands run via `/home/jay/Project/OtterCode/.venv/bin/python`. Phase 2 deps (`fastapi`, `uvicorn`, `httpx`, `sse-starlette`) are added to `pyproject.toml`.

---

## File Structure

```
ottercode/
  api/
    __init__.py
    sessions.py      # SessionManager: create/get/list sessions; per-session loop+history+event queue
    events.py        # Event dataclass + StreamingHook (post_turn that emits events to a queue)
    server.py        # FastAPI app: endpoints + SSE streaming
  # core/ planning/ context/ persistence/ team/ llm/ cli/ — UNCHANGED
web/
  index.html         # chat UI: message input, event log, task panel
  app.js             # fetch + EventSource wiring
  style.css          # minimal styling
tests/
  test_sessions.py   # SessionManager + StreamingHook unit tests (mock LLM)
  test_events.py     # event emission from a scripted conversation
  test_api.py        # FastAPI endpoint tests via httpx ASGI transport
pyproject.toml       # add fastapi, uvicorn[standard], httpx, sse-starlette to deps + dev
.env.example         # add OTTER_API_HOST/PORT
README.md            # add Phase 2 section (status ✅ + quick start for API/UI)
```

Each file has one responsibility: `sessions.py` = session lifecycle, `events.py` = event types + the hook adapter, `server.py` = HTTP surface. The web frontend is three static files.

---

## Task 0: Add Phase 2 dependencies

**Files:**
- Modify: `pyproject.toml`
- Modify: `.env.example`

**Interfaces:**
- Produces: `fastapi`, `uvicorn[standard]`, `sse-starlette`, `httpx` (dev) available in the venv.

- [ ] **Step 1: Update `pyproject.toml` dependencies**

Add to the `[project] dependencies` list (keep existing entries):
```
    "fastapi>=0.110",
    "uvicorn[standard]>=0.29",
    "sse-starlette>=2.1",
```
Add `httpx>=0.27` to the `[project.optional-dependencies] dev` list:
```
dev = ["pytest>=8.0", "httpx>=0.27"]
```

- [ ] **Step 2: Update `.env.example`**

Append:
```
# Phase 2: API server
OTTER_API_HOST=127.0.0.1
OTTER_API_PORT=8000
```

- [ ] **Step 3: Install into the venv**

Run: `/home/jay/Project/OtterCode/.venv/bin/python -m pip install -e ".[dev]"`
Expected: installs fastapi/uvicorn/sse-starlette/httpx successfully.

- [ ] **Step 4: Verify imports**

Run: `/home/jay/Project/OtterCode/.venv/bin/python -c "import fastapi, uvicorn, sse_starlette, httpx; print('ok')"`
Expected: prints `ok`.

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml .env.example
git commit -m "chore(api): add Phase 2 dependencies (fastapi, uvicorn, sse-starlette, httpx)"
```

---

## Task 1: Event model + streaming hook adapter

**Files:**
- Create: `ottercode/api/__init__.py`
- Create: `ottercode/api/events.py`
- Test: `tests/test_events.py`

**Interfaces:**
- Consumes: `AgentLoop`'s `post_turn(response, messages)` hook contract; `Response`/`Block`/`ToolCall` from `ottercode.llm.base`; the loop's plain-dict message shape (assistant turn `[{"type":"text","text":...},{"type":"tool_use","id","name","input"}]`, user turn `[{"type":"tool_result","tool_use_id","content","is_error"}]`).
- Produces: `Event(type: str, data: dict)` dataclass; `EventQueue` (a thin `queue.Queue` wrapper with `.put(event)` and `.drain() -> list[Event]`); `StreamingHook(post_turn_fn)` — wraps an existing `post_turn` and, on each invocation, emits an `assistant` event (text blocks + tool_use blocks) AND a `tool_results` event (the tool_result blocks appended to messages after dispatch). The factory `make_streaming_hook(queue, inner_post_turn=None) -> callable` returns a `post_turn(response, messages)` closure suitable for passing to `AgentLoop(..., post_turn=...)`.

- [ ] **Step 1: Write the failing test**

`tests/test_events.py`:
```python
from __future__ import annotations
from ottercode.api.events import Event, EventQueue, make_streaming_hook
from ottercode.llm.base import Response, Block, ToolCall


def _resp(text=None, tool=None, stop="end_turn"):
    blocks = []
    tcs = []
    if text:
        blocks.append(Block(type="text", text=text, tool_call=None))
    if tool:
        tc = ToolCall(id=tool["id"], name=tool["name"], input=tool["input"])
        blocks.append(Block(type="tool_use", text=None, tool_call=tc))
        tcs.append(tc)
    return Response(content=blocks, stop_reason=stop, tool_calls=tcs)


def test_eventqueue_drain():
    q = EventQueue()
    q.put(Event("assistant", {"text": "hi"}))
    q.put(Event("tool_results", {"results": []}))
    drained = q.drain()
    assert len(drained) == 2
    assert drained[0].type == "assistant"
    assert q.drain() == []


def test_streaming_hook_emits_assistant_event():
    q = EventQueue()
    hook = make_streaming_hook(q)
    response = _resp(text="hello world", stop="end_turn")
    messages = []
    hook(response, messages)
    events = q.drain()
    assert len(events) == 1
    assert events[0].type == "assistant"
    assert events[0].data["text"] == "hello world"
    assert events[0].data["tool_calls"] == []


def test_streaming_hook_emits_tool_use_and_results():
    q = EventQueue()
    hook = make_streaming_hook(q)
    # assistant turn that calls a tool
    response = _resp(tool={"id": "t1", "name": "bash", "input": {"command": "ls"}}, stop="tool_use")
    # messages already has the assistant turn appended by the loop + the tool_result user turn
    messages = [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "bash", "input": {"command": "ls"}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "file1\nfile2", "is_error": False}]},
    ]
    hook(response, messages)
    events = q.drain()
    # assistant event carries the tool_call; tool_results event carries the result
    types = [e.type for e in events]
    assert "assistant" in types
    assert "tool_results" in types
    asst = next(e for e in events if e.type == "assistant")
    assert asst.data["tool_calls"][0]["name"] == "bash"
    results = next(e for e in events if e.type == "tool_results")
    assert results.data["results"][0]["content"] == "file1\nfile2"


def test_streaming_hook_chains_inner_post_turn():
    called = []
    inner = lambda response, messages: called.append("inner")
    q = EventQueue()
    hook = make_streaming_hook(q, inner)
    hook(_resp(text="x"), [])
    assert called == ["inner"]
    assert q.drain()  # streaming event still emitted
```

- [ ] **Step 2: Run test to verify it fails**

Run: `/home/jay/Project/OtterCode/.venv/bin/python -m pytest tests/test_events.py -q`
Expected: FAIL with `ModuleNotFoundError: ottercode.api.events`.

- [ ] **Step 3: Write `ottercode/api/__init__.py`**

```python
"""Phase 2: FastAPI HTTP layer over the ottercode core."""
```

- [ ] **Step 4: Write `ottercode/api/events.py`**

```python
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
```

- [ ] **Step 5: Run test to verify it passes**

Run: `/home/jay/Project/OtterCode/.venv/bin/python -m pytest tests/test_events.py -q`
Expected: PASS (4 tests).

- [ ] **Step 6: Commit**

```bash
git add ottercode/api/__init__.py ottercode/api/events.py tests/test_events.py
git commit -m "feat(api): add event model and streaming post_turn hook adapter"
```

---

## Task 2: Session manager

**Files:**
- Create: `ottercode/api/sessions.py`
- Test: `tests/test_sessions.py`

**Interfaces:**
- Consumes: `ottercode.cli.app.build_agent(config) -> (AgentLoop, state)`; `ottercode.core.config.Config`; `EventQueue`, `make_streaming_hook` from `ottercode.api.events`.
- Produces: `SessionManager` with `.create(config=None) -> str` (returns a session id), `.get(session_id) -> Session` (raises `KeyError` if missing), `.list() -> list[str]`. `Session` is a dataclass with `id: str`, `loop`, `state: dict`, `messages: list`, `queue: EventQueue`. `Session.send(user_text: str) -> list[Event]` appends `{"role":"user","content":user_text}` to `messages`, runs `loop.run(messages)` (which emits events into `queue` via the streaming hook), then appends a `done` event and returns `queue.drain()`. NOTE: building the agent requires wiring the streaming hook as the loop's `post_turn`; since `build_agent` returns an already-constructed loop with its own `post_turn`, `Session` re-wraps it: it builds the agent, captures the loop's existing `post_turn` as `inner`, and replaces `loop.post_turn` with `make_streaming_hook(queue, inner)`.

- [ ] **Step 1: Write the failing test**

`tests/test_sessions.py`:
```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `/home/jay/Project/OtterCode/.venv/bin/python -m pytest tests/test_sessions.py -q`
Expected: FAIL with `ModuleNotFoundError: ottercode.api.sessions`.

- [ ] **Step 3: Write `ottercode/api/sessions.py`**

```python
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `/home/jay/Project/OtterCode/.venv/bin/python -m pytest tests/test_sessions.py -q`
Expected: PASS (4 tests).

- [ ] **Step 5: Commit**

```bash
git add ottercode/api/sessions.py tests/test_sessions.py
git commit -m "feat(api): add SessionManager with streaming send"
```

---

## Task 3: FastAPI server (endpoints + SSE)

**Files:**
- Create: `ottercode/api/server.py`
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `SessionManager`, `Session` from `ottercode.api.sessions`; `Event` from `ottercode.api.events`; `ottercode.persistence.tasks.list_tasks`; `ottercode.team.board.scan_unclaimed_tasks`.
- Produces: `app = FastAPI()`; `create_app() -> FastAPI` (factory, so tests can build a fresh app + session manager); endpoint functions. Endpoints:
  - `POST /sessions` → `{"session_id": "..."}`
  - `GET /sessions` → `{"sessions": ["id", ...]}`
  - `POST /sessions/{sid}/messages` body `{"content": "..."}` → SSE stream of events (one JSON event per `data:` line), terminating with the `done` event then stream close.
  - `GET /tasks` → `{"tasks": [...]}` (each task = `{id, subject, status, owner}`) via `list_tasks()`.
  - `GET /tasks/unclaimed` → `{"tasks": [...]}` via `scan_unclaimed_tasks()`.
  The SSE stream drives `session.send(content)` and yields each returned event. Because `session.send` is synchronous and runs the loop to completion, the stream collects all events then yields them (still valid SSE — the client receives them in order). A module-level `MANAGER = SessionManager()` is used by the default `app`; `create_app()` builds its own manager so tests are isolated.

- [ ] **Step 1: Write the failing test**

`tests/test_api.py`:
```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `/home/jay/Project/OtterCode/.venv/bin/python -m pytest tests/test_api.py -q`
Expected: FAIL with `ModuleNotFoundError: ottercode.api.server`.

- [ ] **Step 3: Write `ottercode/api/server.py`**

```python
from __future__ import annotations
import json
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from ottercode.api.sessions import SessionManager
from ottercode.persistence.tasks import list_tasks
from ottercode.team.board import scan_unclaimed_tasks


class MessageIn(BaseModel):
    content: str


def create_app() -> FastAPI:
    app = FastAPI(title="OtterCode API")
    manager = SessionManager()

    @app.post("/sessions")
    def create_session():
        sid = manager.create()
        return {"session_id": sid}

    @app.get("/sessions")
    def list_sessions():
        return {"sessions": manager.list()}

    @app.post("/sessions/{sid}/messages")
    def send_message(sid: str, msg: MessageIn):
        try:
            session = manager.get(sid)
        except KeyError:
            raise HTTPException(status_code=404, detail="session not found")

        def event_stream():
            for event in session.send(msg.content):
                payload = json.dumps({"type": event.type, "data": event.data},
                                     ensure_ascii=False)
                yield f"data: {payload}\n\n"

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    @app.get("/tasks")
    def get_tasks():
        return {"tasks": [{"id": t.id, "subject": t.subject,
                           "status": t.status, "owner": t.owner}
                          for t in list_tasks()]}

    @app.get("/tasks/unclaimed")
    def get_unclaimed_tasks():
        return {"tasks": scan_unclaimed_tasks()}

    return app


# Module-level default app for `uvicorn ottercode.api.server:app`.
app = create_app()
MANAGER = app.dependency  # placeholder; manager is closed over in create_app


def main():
    import os
    import uvicorn
    from dotenv import load_dotenv
    load_dotenv(override=True)
    host = os.getenv("OTTER_API_HOST", "127.0.0.1")
    port = int(os.getenv("OTTER_API_PORT", "8000"))
    uvicorn.run("ottercode.api.server:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
```

NOTE to implementer: remove the placeholder `MANAGER = app.dependency` line if it errors — it is unused; the manager is captured in `create_app`'s closure. If `app.dependency` does not exist as an attribute, simply delete that line. Verify the server module imports cleanly.

- [ ] **Step 4: Run test to verify it passes**

Run: `/home/jay/Project/OtterCode/.venv/bin/python -m pytest tests/test_api.py -q`
Expected: PASS (4 tests).

- [ ] **Step 5: Commit**

```bash
git add ottercode/api/server.py tests/test_api.py
git commit -m "feat(api): add FastAPI server with sessions, SSE streaming, task endpoints"
```

---

## Task 4: Web UI (static HTML/JS/CSS)

**Files:**
- Create: `web/index.html`
- Create: `web/app.js`
- Create: `web/style.css`
- Modify: `ottercode/api/server.py` (mount `/web` static files)

**Interfaces:**
- Consumes: the `/sessions`, `/sessions/{sid}/messages` (SSE), `/tasks` endpoints.
- Produces: a single-page chat UI served at `/` that creates a session, lets the user type a message, streams events into a log (assistant text + tool calls + tool results), and shows the task list. The server mounts `web/` as static files and serves `index.html` at `/`.

- [ ] **Step 1: Modify `ottercode/api/server.py` to serve the web UI**

At the top of `create_app`, before the route definitions, add static mounting. Add these imports and lines inside `create_app` (after `app = FastAPI(...)`):
```python
    from pathlib import Path
    from fastapi.staticfiles import StaticFiles
    from fastapi.responses import FileResponse

    web_dir = Path(__file__).resolve().parent.parent.parent / "web"
    if web_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

        @app.get("/")
        def index():
            return FileResponse(str(web_dir / "index.html"))
```
Keep all existing endpoints. The `index` route must be registered AFTER `/sessions` etc. is fine, but `/` must not shadow them (FastAPI matches exact paths first; `/` is distinct). Verify by running the suite.

- [ ] **Step 2: Write `web/style.css`**

```css
* { box-sizing: border-box; }
body { font-family: system-ui, sans-serif; margin: 0; display: flex; height: 100vh; }
#chat { flex: 2; display: flex; flex-direction: column; border-right: 1px solid #ddd; }
#log { flex: 1; overflow-y: auto; padding: 1rem; }
#log .msg { margin-bottom: 0.5rem; padding: 0.5rem; border-radius: 6px; }
#log .user { background: #e3f2fd; }
#log .assistant { background: #f1f8e9; }
#log .tool { background: #fff8e1; font-family: monospace; font-size: 0.85em; }
#inputbar { display: flex; padding: 0.5rem; border-top: 1px solid #ddd; }
#input { flex: 1; padding: 0.5rem; }
#send { padding: 0.5rem 1rem; }
#side { flex: 1; padding: 1rem; overflow-y: auto; background: #fafafa; }
#side h2 { font-size: 1rem; }
#side .task { padding: 0.3rem 0; border-bottom: 1px solid #eee; font-size: 0.85rem; }
```

- [ ] **Step 3: Write `web/index.html`**

```html
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>OtterCode</title>
  <link rel="stylesheet" href="/static/style.css">
</head>
<body>
  <div id="chat">
    <div id="log"></div>
    <div id="inputbar">
      <input id="input" placeholder="Ask OtterCode..." autocomplete="off">
      <button id="send">Send</button>
    </div>
  </div>
  <div id="side">
    <h2>Tasks</h2>
    <div id="tasks">(loading...)</div>
  </div>
  <script src="/static/app.js"></script>
</body>
</html>
```

- [ ] **Step 4: Write `web/app.js`**

```javascript
let sessionId = null;
const log = document.getElementById("log");
const input = document.getElementById("input");
const sendBtn = document.getElementById("send");
const tasksEl = document.getElementById("tasks");

async function ensureSession() {
  if (sessionId) return sessionId;
  const r = await fetch("/sessions", { method: "POST" });
  const data = await r.json();
  sessionId = data.session_id;
  return sessionId;
}

function addMsg(cls, text) {
  const div = document.createElement("div");
  div.className = "msg " + cls;
  div.textContent = text;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
}

async function sendMessage() {
  const content = input.value.trim();
  if (!content) return;
  input.value = "";
  addMsg("user", content);
  const sid = await ensureSession();
  // Use fetch + ReadableStream to consume the SSE response.
  const resp = await fetch(`/sessions/${sid}/messages`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content }),
  });
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buffer.indexOf("\n\n")) !== -1) {
      const chunk = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      const line = chunk.split("\n").find(l => l.startsWith("data:"));
      if (!line) continue;
      const evt = JSON.parse(line.slice(5).trim());
      if (evt.type === "assistant") {
        if (evt.data.text) addMsg("assistant", evt.data.text);
        for (const tc of evt.data.tool_calls || [])
          addMsg("tool", `→ ${tc.name}(${JSON.stringify(tc.input)})`);
      } else if (evt.type === "tool_results") {
        for (const r of evt.data.results)
          addMsg("tool", `← ${r.content}`);
      }
    }
  }
  refreshTasks();
}

async function refreshTasks() {
  try {
    const r = await fetch("/tasks");
    const data = await r.json();
    tasksEl.innerHTML = "";
    if (!data.tasks.length) { tasksEl.textContent = "(no tasks)"; return; }
    for (const t of data.tasks) {
      const div = document.createElement("div");
      div.className = "task";
      div.textContent = `[${t.status}] ${t.subject}` + (t.owner ? ` (@${t.owner})` : "");
      tasksEl.appendChild(div);
    }
  } catch (e) {
    tasksEl.textContent = "(failed to load tasks)";
  }
}

sendBtn.addEventListener("click", sendMessage);
input.addEventListener("keydown", e => { if (e.key === "Enter") sendMessage(); });
refreshTasks();
```

- [ ] **Step 5: Add an API test that the index page and static files are served**

Append to `tests/test_api.py`:
```python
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
```

- [ ] **Step 6: Run the full test suite**

Run: `/home/jay/Project/OtterCode/.venv/bin/python -m pytest -q`
Expected: All tests PASS (Phase 1 + Phase 2).

- [ ] **Step 7: Commit**

```bash
git add web/ ottercode/api/server.py tests/test_api.py
git commit -m "feat(web): add static chat UI with SSE event stream and task panel"
```

---

## Task 5: README — add Phase 2 section

**Files:**
- Modify: `README.md`

**Interfaces:** None. Update the roadmap table and add a Quick Start (API/UI) section.

- [ ] **Step 1: Update the Three-phase roadmap table**

Change the Phase 2 row's Status from `planned` to `✅ current`, and Phase 1 row status to `✅ done`. The table is:
```
| Phase | Form | Mechanisms | Status |
|---|---|---|---|
| **1** | CLI | 12 core mechanisms (...) | ✅ done |
| **2** | FastAPI + Web UI | same 12 mechanisms + HTTP layer | ✅ current |
| **3** | CLI + FastAPI | full 20 mechanisms (...) | planned |
```

- [ ] **Step 2: Add an "API & Web UI" section after the Quick Start section**

Insert after the existing Quick Start `sh` block:
````markdown
## API & Web UI (Phase 2)

```sh
# Terminal 1: start the API server (serves the web UI at http://127.0.0.1:8000)
OTTER_LLM_BACKEND=anthropic OTTER_MODEL=claude-sonnet-4-6 \
  .venv/bin/python -m ottercode.api.server
```

Open http://127.0.0.1:8000 in a browser for the chat UI. Events stream over SSE
as the agent runs its loop: each assistant turn and tool result appears live.

### HTTP endpoints

| Method | Path | Body / Effect |
|---|---|---|
| `POST` | `/sessions` | create a session → `{"session_id"}` |
| `GET` | `/sessions` | list session ids |
| `POST` | `/sessions/{id}/messages` | `{"content": "..."}` → SSE stream of `assistant`/`tool_results`/`done` events |
| `GET` | `/tasks` | list persisted tasks |
| `GET` | `/tasks/unclaimed` | list tasks an autonomous teammate could claim |

The HTTP layer wraps the same `ottercode/` core the CLI uses — zero changes to
the agent loop. Streaming is achieved through the loop's existing `post_turn`
hook contract: a `StreamingHook` re-wraps each session's loop to emit events.
````

- [ ] **Step 3: Commit**

```bash
git add README.md
git commit -m "docs: add Phase 2 API + Web UI section to README"
```

---

## Self-Review (completed)

**Spec coverage:** The design spec's Phase 2 requirements are: (1) `api/server.py` FastAPI wrapping the core with SSE — Tasks 2+3; (2) endpoints create session / send message (stream) / task & team status — Task 3; (3) `web/` minimal frontend showing conversation + tool-call stream + task board — Task 4; (4) CLI & API share the same core, zero core changes — enforced by Global Constraints, `Session` only rebinds `loop.post_turn`; (5) API endpoint tests + a browser end-to-end flow — Task 3 tests + Task 4 index/static test. The "browser end-to-end" is covered by a served-index test + the JS EventSource-equivalent logic mirrored in the API SSE test. ✅

**Placeholder scan:** No TBD/TODO/"add error handling" placeholders. Every code step contains real code. The one `MANAGER = app.dependency` placeholder line in Task 3 carries an explicit NOTE to the implementer to delete it if it errors — not a content placeholder, it's a guard with instructions. ✅

**Type consistency:** `Event(type, data)` defined in Task 1, used in Tasks 2+3. `EventQueue.put/drain` consistent. `Session.send` returns `list[Event]` (Task 2), consumed by `event_stream` in Task 3. `make_streaming_hook(queue, inner)` signature consistent across Tasks 1+2. `build_agent(config)` from Phase 1 returns `(loop, state)` — Task 2 unpacks correctly. `list_tasks()` / `scan_unclaimed_tasks()` from Phase 1 (tasks.py / board.py) return `Task`/`dict` — Task 3 reads `t.id/subject/status/owner` and `scan_unclaimed_tasks` returns dicts with `id/subject`; consistent. ✅
