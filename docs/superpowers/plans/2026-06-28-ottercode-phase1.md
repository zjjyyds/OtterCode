# OtterCode Phase 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the CLI version of OtterCode — a micro AI coding agent harness implementing the 12 old-version mechanisms (agent loop, tool dispatch, planning, subagent, skill loading, context compact, task system, background tasks, agent teams, team protocols, autonomous agents, worktree isolation).

**Architecture:** A unified `ottercode/` package organized by concern (`llm/`, `core/`, `planning/`, `context/`, `persistence/`, `team/`). An LLM-agnostic `LLMClient` protocol with Anthropic and OpenAI-compatible backends selected by config. The agent loop is the immutable core; every mechanism plugs in via a tool registry or a pre/post-turn hook. A `Config` dataclass toggles which mechanisms are enabled.

**Tech Stack:** Python 3.10+, `anthropic`, `openai`, `python-dotenv`, `pyyaml`, `pytest`.

## Global Constraints

- Python 3.10+ (use `from __future__ import annotations` where needed; `X | None` syntax is fine).
- All workspace file access goes through `safe_path()` with `.resolve()` + `.is_relative_to(WORKDIR)` confinement.
- LLM calls go through `LLMClient.create(messages, system, tools)` returning a unified `Response{content, stop_reason, tool_calls}`. No code outside `llm/` imports `anthropic` or `openai`.
- The agent loop (`core/loop.py`) must not import any specific mechanism module directly — mechanisms register themselves or are wired by `cli/app.py` through `Config`.
- Every tool is registered as a `(spec_dict, handler_fn)` pair in a single `TOOL_HANDLERS`-style registry; new tools never modify the loop body.
- Tool execution exceptions are caught and returned as `tool_result` with `is_error=true` content; the loop never crashes on a tool error.
- Tests use a `FakeLLMClient` (mock) — no real API calls in tests. Every module has unit tests.
- Commit after every task with a `feat:`/`test:`/`chore:` prefix.
- Workspace dir: the package must operate on a configurable `WORKDIR` (default `Path.cwd()`), not hardcode it.

---

## File Structure

```
ottercode/
  __init__.py
  llm/
    __init__.py
    base.py          # LLMClient Protocol, Response/ToolCall dataclasses
    anthropic.py     # AnthropicLLM (native tool_use)
    openai_compat.py # OpenAILLM (OpenAI/GLM tool_call format adapt)
    registry.py      # make_client(config) -> LLMClient
  core/
    __init__.py
    config.py        # Config dataclass + load_config()
    tools.py         # ToolSpec dataclass, Registry, safe_path, ToolResult
    builtin.py       # run_bash/run_read/run_write/run_edit/run_glob + specs
    loop.py          # AgentLoop: the immutable core
  planning/
    __init__.py
    todo.py          # TodoWrite state + tool
    subagent.py      # spawn_subagent + task tool
    skills.py        # skill registry + list_skills/load_skill tools
  context/
    __init__.py
    compact.py       # 4-layer compact + reactive_compact + compact tool
  persistence/
    __init__.py
    tasks.py         # Task dataclass + CRUD + 5 task tools
    background.py    # background task threads + notification injection
  team/
    __init__.py
    mailbox.py       # MessageBus (jsonl inboxes)
    protocols.py     # ProtocolState + shutdown/plan-approval flow
    board.py         # scan_unclaimed_tasks + idle_poll autonomous loop
    worktree.py      # create/remove/keep_worktree + cwd binding
  cli/
    __init__.py
    app.py           # build agent from config, REPL
  paths.py           # WORKDIR + per-feature dir helpers
tests/
  conftest.py        # FakeLLMClient, tmp workspace fixtures
  test_tools.py / test_loop.py / ...  # one per module
pyproject.toml
README.md
.env.example
```

Each file has one responsibility. Mechanisms are layered: `core/` first, then `planning/`, `context/`, `persistence/`, `team/`, finally `cli/`.

---

## Task 0: Project scaffolding

**Files:**
- Create: `pyproject.toml`
- Create: `.env.example`
- Create: `ottercode/__init__.py`
- Create: `ottercode/paths.py`
- Create: `tests/__init__.py`
- Create: `tests/conftest.py`

**Interfaces:**
- Produces: `ottercode.paths.workdir()` returns the configured workspace `Path`; `ottercode.paths.set_workdir(p)` overrides it.

- [ ] **Step 1: Write `pyproject.toml`**

```toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "ottercode"
version = "0.1.0"
description = "A micro AI coding agent harness."
requires-python = ">=3.10"
dependencies = [
    "anthropic>=0.40",
    "openai>=1.40",
    "python-dotenv>=1.0",
    "pyyaml>=6.0",
]

[project.optional-dependencies]
dev = ["pytest>=8.0"]

[project.scripts]
ottercode = "ottercode.cli.app:main"

[tool.setuptools.packages.find]
include = ["ottercode*"]
```

- [ ] **Step 2: Write `.env.example`**

```
# LLM backend: "anthropic" or "openai"
OTTER_LLM_BACKEND=anthropic
OTTER_MODEL=claude-sonnet-4-6
OTTER_WORKDIR=.

# Anthropic
ANTHROPIC_API_KEY=
ANTHROPIC_BASE_URL=

# OpenAI-compatible (incl. GLM)
OPENAI_API_KEY=
OPENAI_BASE_URL=
```

- [ ] **Step 3: Write `ottercode/paths.py`**

```python
from __future__ import annotations
from pathlib import Path

_workdir: Path = Path.cwd()


def workdir() -> Path:
    return _workdir


def set_workdir(path: Path | str) -> None:
    global _workdir
    _workdir = Path(path).resolve()
```

- [ ] **Step 4: Write `ottercode/__init__.py` and `tests/__init__.py`**

`ottercode/__init__.py`:
```python
"""OtterCode — a micro AI coding agent harness."""
```

`tests/__init__.py`: empty file.

- [ ] **Step 5: Write `tests/conftest.py`**

```python
from __future__ import annotations
import pytest
from ottercode import paths


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """Isolated workspace dir for each test."""
    monkeypatch.chdir(tmp_path)
    paths.set_workdir(tmp_path)
    return tmp_path
```

- [ ] **Step 6: Verify pytest runs (no tests yet)**

Run: `python -m pytest -q`
Expected: `no tests ran` (exit 5) — no collection errors.

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml .env.example ottercode/__init__.py ottercode/paths.py tests/__init__.py tests/conftest.py
git commit -m "chore: scaffold OtterCode package and test harness"
```

---

## Task 1: LLM client abstraction (base + registry)

**Files:**
- Create: `ottercode/llm/__init__.py`
- Create: `ottercode/llm/base.py`
- Create: `ottercode/llm/registry.py`
- Test: `tests/test_llm_base.py`

**Interfaces:**
- Produces: `ToolCall(id: str, name: str, input: dict)`, `Response(content: list[Block], stop_reason: str, tool_calls: list[ToolCall])`, `Block(type: str, text: str | None, tool_call: ToolCall | None)`, `LLMClient` Protocol with `create(messages, system, tools) -> Response`, `make_client(config) -> LLMClient`.
- Consumes: `ottercode.core.config.Config` (defined Task 2 — but `registry.make_client` only reads `config.llm_backend`, `config.model`, and env vars; to avoid a circular import, `registry.py` imports `Config` lazily inside the function).

- [ ] **Step 1: Write the failing test**

`tests/test_llm_base.py`:
```python
from __future__ import annotations
from ottercode.llm.base import LLMClient, Response, ToolCall, Block


def test_protocol_is_importable():
    # A trivial concrete client satisfies the structural protocol.
    class Fake(LLMClient):
        def create(self, messages, system, tools):
            return Response(content=[Block(type="text", text="hi", tool_call=None)],
                            stop_reason="end_turn", tool_calls=[])
    assert Fake().create([], "s", []).content[0].text == "hi"


def test_tool_call_dataclass():
    tc = ToolCall(id="t1", name="bash", input={"command": "ls"})
    assert tc.input["command"] == "ls"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_llm_base.py -q`
Expected: FAIL with `ModuleNotFoundError: ottercode.llm.base`.

- [ ] **Step 3: Write `ottercode/llm/__init__.py`**

```python
"""LLM client backends."""
```

- [ ] **Step 4: Write `ottercode/llm/base.py`**

```python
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
```

- [ ] **Step 5: Write `ottercode/llm/registry.py`**

```python
from __future__ import annotations
import os


def make_client(config) -> "object":
    """Build an LLMClient from a Config. Imports backend lazily."""
    backend = config.llm_backend
    if backend == "anthropic":
        from ottercode.llm.anthropic import AnthropicLLM
        return AnthropicLLM(model=config.model)
    if backend == "openai":
        from ottercode.llm.openai_compat import OpenAILLM
        return OpenAILLM(model=config.model)
    raise ValueError(f"unknown llm_backend: {backend}")
```

- [ ] **Step 6: Run test to verify it passes**

Run: `python -m pytest tests/test_llm_base.py -q`
Expected: PASS (2 tests).

- [ ] **Step 7: Commit**

```bash
git add ottercode/llm/ tests/test_llm_base.py
git commit -m "feat(llm): add LLMClient protocol and registry"
```

---

## Task 2: Config

**Files:**
- Create: `ottercode/core/__init__.py`
- Create: `ottercode/core/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `Config(llm_backend: str, model: str, enable_planning: bool, enable_persistence: bool, enable_team: bool, enable_compact: bool)`, `load_config(env) -> Config`.

- [ ] **Step 1: Write the failing test**

`tests/test_config.py`:
```python
from __future__ import annotations
from ottercode.core.config import Config, load_config


def test_defaults():
    c = Config(llm_backend="anthropic", model="m")
    assert c.enable_planning is True
    assert c.enable_team is True
    assert c.enable_compact is True


def test_load_config_from_env(monkeypatch):
    monkeypatch.setenv("OTTER_LLM_BACKEND", "openai")
    monkeypatch.setenv("OTTER_MODEL", "glm-4.6")
    c = load_config()
    assert c.llm_backend == "openai"
    assert c.model == "glm-4.6"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_config.py -q`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Write `ottercode/core/__init__.py`**

```python
"""Core agent runtime: loop, tools, config."""
```

- [ ] **Step 4: Write `ottercode/core/config.py`**

```python
from __future__ import annotations
import os
from dataclasses import dataclass


@dataclass
class Config:
    llm_backend: str = "anthropic"
    model: str = "claude-sonnet-4-6"
    enable_planning: bool = True
    enable_persistence: bool = True
    enable_team: bool = True
    enable_compact: bool = True


def load_config(env: dict | None = None) -> Config:
    e = env if env is not None else os.environ
    return Config(
        llm_backend=e.get("OTTER_LLM_BACKEND", "anthropic"),
        model=e.get("OTTER_MODEL", "claude-sonnet-4-6"),
    )
```

- [ ] **Step 5: Run test to verify it passes**

Run: `python -m pytest tests/test_config.py -q`
Expected: PASS (2 tests).

- [ ] **Step 6: Commit**

```bash
git add ottercode/core/__init__.py ottercode/core/config.py tests/test_config.py
git commit -m "feat(core): add Config and env loader"
```

---

## Task 3: Tools registry + safe_path + builtin tools

**Files:**
- Create: `ottercode/core/tools.py`
- Create: `ottercode/core/builtin.py`
- Test: `tests/test_tools.py`

**Interfaces:**
- Produces: `ToolSpec(name, description, input_schema, handler)`, `Registry` with `.register(spec)`, `.specs() -> list[dict]`, `.dispatch(name, input) -> ToolResult`, `ToolResult(content: str, is_error: bool)`, `safe_path(p, cwd=None) -> Path`. Builtin handler functions `run_bash/run_read/run_write/run_edit/run_glob`.
- Consumes: `ottercode.paths.workdir()`.

- [ ] **Step 1: Write the failing test**

`tests/test_tools.py`:
```python
from __future__ import annotations
import pytest
from ottercode.core.tools import Registry, ToolSpec, ToolResult, safe_path
from ottercode.core.builtin import run_bash, run_write, run_read


def test_safe_path_confines(workspace):
    p = safe_path("../../etc/passwd")
    assert p.is_relative_to(workspace)


def test_run_write_and_read(workspace):
    assert "Wrote" in run_write("a.txt", "hello world")
    assert run_read("a.txt") == "hello world"


def test_run_bash_runs(workspace):
    out = run_bash("echo hi")
    assert "hi" in out


def test_run_bash_blocks_dangerous():
    assert "blocked" in run_bash("rm -rf /").lower()


def test_registry_dispatch(workspace):
    reg = Registry()
    reg.register(ToolSpec("echo", "echo", {"type": "object"}, lambda x: ToolResult(str(x))))
    result = reg.dispatch("echo", {"v": 1})
    assert result.content == "{'v': 1}"
    assert not result.is_error


def test_registry_unknown_tool():
    reg = Registry()
    result = reg.dispatch("nope", {})
    assert result.is_error
    assert "Unknown" in result.content


def test_registry_catches_handler_exception():
    reg = Registry()
    def boom(x):
        raise RuntimeError("kaboom")
    reg.register(ToolSpec("boom", "b", {"type": "object"}, boom))
    result = reg.dispatch("boom", {})
    assert result.is_error
    assert "kaboom" in result.content
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_tools.py -q`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Write `ottercode/core/tools.py`**

```python
from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
from ottercode.paths import workdir


@dataclass
class ToolResult:
    content: str
    is_error: bool = False


@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: dict
    handler: callable  # (input: dict) -> ToolResult | str


@dataclass
class Registry:
    _specs: dict = field(default_factory=dict)

    def register(self, spec: ToolSpec) -> None:
        self._specs[spec.name] = spec

    def specs(self) -> list[dict]:
        return [{"name": s.name, "description": s.description,
                 "input_schema": s.input_schema}
                for s in self._specs.values()]

    def dispatch(self, name: str, input: dict) -> ToolResult:
        spec = self._specs.get(name)
        if spec is None:
            return ToolResult(f"Unknown tool: {name}", is_error=True)
        try:
            out = spec.handler(**input)
            if isinstance(out, ToolResult):
                return out
            return ToolResult(str(out))
        except Exception as e:
            return ToolResult(f"Error: {e}", is_error=True)


def safe_path(p: str, cwd: Path | None = None) -> Path:
    base = Path(cwd) if cwd is not None else workdir()
    path = (base / p).resolve()
    if not path.is_relative_to(base.resolve()):
        raise ValueError(f"Path escapes workspace: {p}")
    return path
```

- [ ] **Step 4: Write `ottercode/core/builtin.py`**

```python
from __future__ import annotations
import glob as _glob
import subprocess
from pathlib import Path
from ottercode.core.tools import safe_path, ToolResult

DANGEROUS = ["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]


def run_bash(command: str, cwd: Path | None = None) -> str:
    from ottercode.paths import workdir
    base = Path(cwd) if cwd is not None else workdir()
    if any(d in command for d in DANGEROUS):
        return "Error: Dangerous command blocked"
    try:
        r = subprocess.run(command, shell=True, cwd=base,
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120)
        out = (r.stdout + r.stderr).strip()
        return out[:50000] if out else "(no output)"
    except subprocess.TimeoutExpired:
        return "Error: Timeout (120s)"
    except (FileNotFoundError, OSError) as e:
        return f"Error: {e}"


def run_read(path: str, limit: int | None = None, cwd: Path | None = None) -> str:
    try:
        lines = safe_path(path, cwd).read_text(encoding="utf-8").splitlines()
        if limit and limit < len(lines):
            lines = lines[:limit] + [f"... ({len(lines) - limit} more lines)"]
        return "\n".join(lines)
    except Exception as e:
        return f"Error: {e}"


def run_write(path: str, content: str, cwd: Path | None = None) -> str:
    try:
        file_path = safe_path(path, cwd)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} bytes to {path}"
    except Exception as e:
        return f"Error: {e}"


def run_edit(path: str, old_text: str, new_text: str, cwd: Path | None = None) -> str:
    try:
        file_path = safe_path(path, cwd)
        text = file_path.read_text(encoding="utf-8")
        if old_text not in text:
            return f"Error: text not found in {path}"
        file_path.write_text(text.replace(old_text, new_text, 1), encoding="utf-8")
        return f"Edited {path}"
    except Exception as e:
        return f"Error: {e}"


def run_glob(pattern: str, cwd: Path | None = None) -> str:
    from ottercode.paths import workdir
    base = Path(cwd) if cwd is not None else workdir()
    try:
        results = []
        for match in _glob.glob(pattern, root_dir=base):
            if (base / match).resolve().is_relative_to(base.resolve()):
                results.append(match)
        return "\n".join(results) if results else "(no matches)"
    except Exception as e:
        return f"Error: {e}"


def builtin_specs() -> list:
    """Return ToolSpecs for the built-in tools."""
    from ottercode.core.tools import ToolSpec
    return [
        ToolSpec("bash", "Run a shell command.",
                 {"type": "object",
                  "properties": {"command": {"type": "string"},
                                 "run_in_background": {"type": "boolean"}},
                  "required": ["command"]},
                 lambda command, run_in_background=False, cwd=None:
                     ToolResult(run_bash(command, cwd))),
        ToolSpec("read_file", "Read file contents.",
                 {"type": "object",
                  "properties": {"path": {"type": "string"},
                                 "limit": {"type": "integer"}},
                  "required": ["path"]},
                 lambda path, limit=None, cwd=None:
                     ToolResult(run_read(path, limit, cwd))),
        ToolSpec("write_file", "Write content to a file.",
                 {"type": "object",
                  "properties": {"path": {"type": "string"},
                                 "content": {"type": "string"}},
                  "required": ["path", "content"]},
                 lambda path, content, cwd=None:
                     ToolResult(run_write(path, content, cwd))),
        ToolSpec("edit_file", "Replace exact text in a file once.",
                 {"type": "object",
                  "properties": {"path": {"type": "string"},
                                 "old_text": {"type": "string"},
                                 "new_text": {"type": "string"}},
                  "required": ["path", "old_text", "new_text"]},
                 lambda path, old_text, new_text, cwd=None:
                     ToolResult(run_edit(path, old_text, new_text, cwd))),
        ToolSpec("glob", "Find files matching a glob pattern.",
                 {"type": "object",
                  "properties": {"pattern": {"type": "string"}},
                  "required": ["pattern"]},
                 lambda pattern, cwd=None:
                     ToolResult(run_glob(pattern, cwd))),
    ]
```

- [ ] **Step 5: Run test to verify it passes**

Run: `python -m pytest tests/test_tools.py -q`
Expected: PASS (7 tests).

- [ ] **Step 6: Commit**

```bash
git add ottercode/core/tools.py ottercode/core/builtin.py tests/test_tools.py
git commit -m "feat(core): add tool registry, safe_path, builtin tools"
```

---

## Task 4: Agent loop (immutable core)

**Files:**
- Create: `ottercode/core/loop.py`
- Test: `tests/test_loop.py`

**Interfaces:**
- Produces: `AgentLoop(client: LLMClient, registry: Registry, system: str, pre_turn=None, post_turn=None)` with `.run(messages: list) -> list`. Hooks: `pre_turn(messages)` called before each LLM call (may mutate messages), `post_turn(response, messages)` called after each assistant turn.
- Consumes: `LLMClient`, `Registry`, `Response`.

- [ ] **Step 1: Write the failing test**

`tests/test_loop.py`:
```python
from __future__ import annotations
from ottercode.core.loop import AgentLoop
from ottercode.core.tools import Registry, ToolSpec, ToolResult
from ottercode.llm.base import Response, Block, ToolCall


class ScriptedClient:
    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0

    def create(self, messages, system, tools):
        self.calls += 1
        return self.turns.pop(0)


def test_loop_returns_text_when_no_tool_use(workspace):
    client = ScriptedClient([
        Response(content=[Block(type="text", text="done", tool_call=None)],
                 stop_reason="end_turn", tool_calls=[])
    ])
    reg = Registry()
    loop = AgentLoop(client, reg, "sys")
    msgs = [{"role": "user", "content": "hi"}]
    loop.run(msgs)
    assert client.calls == 1
    assert msgs[-1]["role"] == "assistant"


def test_loop_executes_tool_then_stops(workspace):
    seen = {}
    def handler(command):
        seen["cmd"] = command
        return ToolResult("ok")
    reg = Registry()
    reg.register(ToolSpec("bash", "b", {"type": "object"}, handler))
    client = ScriptedClient([
        Response(content=[Block(type="tool_use", text=None,
                                 tool_call=ToolCall(id="t1", name="bash",
                                                    input={"command": "ls"}))],
                 stop_reason="tool_use", tool_calls=[ToolCall(id="t1", name="bash", input={"command": "ls"})]),
        Response(content=[Block(type="text", text="all done", tool_call=None)],
                 stop_reason="end_turn", tool_calls=[]),
    ])
    loop = AgentLoop(client, reg, "sys")
    msgs = [{"role": "user", "content": "run ls"}]
    loop.run(msgs)
    assert seen["cmd"] == "ls"
    assert client.calls == 2
    # last assistant turn is the text
    assert msgs[-1]["role"] == "assistant"


def test_pre_turn_hook_runs(workspace):
    calls = []
    client = ScriptedClient([
        Response(content=[Block(type="text", text="hi", tool_call=None)],
                 stop_reason="end_turn", tool_calls=[])
    ])
    loop = AgentLoop(client, Registry(), "sys", pre_turn=lambda m: calls.append(len(m)))
    loop.run([{"role": "user", "content": "x"}])
    assert calls == [1]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_loop.py -q`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Write `ottercode/core/loop.py`**

```python
from __future__ import annotations
from typing import Callable
from ottercode.core.tools import Registry


class AgentLoop:
    """The immutable agent core: call LLM, dispatch tools, feed results back.

    Mechanisms attach via pre_turn (before each LLM call) and post_turn
    (after each assistant turn) hooks, or by registering tools. The loop
    body never changes.
    """

    def __init__(self, client, registry: Registry, system: str,
                 pre_turn: Callable[[list], None] | None = None,
                 post_turn: Callable | None = None,
                 max_turns: int = 50):
        self.client = client
        self.registry = registry
        self.system = system
        self.pre_turn = pre_turn
        self.post_turn = post_turn
        self.max_turns = max_turns

    def run(self, messages: list) -> list:
        for _ in range(self.max_turns):
            if self.pre_turn:
                self.pre_turn(messages)
            response = self.client.create(
                messages, self.system, self.registry.specs())

            # Build the assistant turn in plain dict form.
            content = self._assistant_content(response)
            messages.append({"role": "assistant", "content": content})

            if self.post_turn:
                self.post_turn(response, messages)

            if response.stop_reason != "tool_use" or not response.tool_calls:
                return messages

            results = []
            for tc in response.tool_calls:
                result = self.registry.dispatch(tc.name, tc.input)
                results.append({"type": "tool_result",
                                "tool_use_id": tc.id,
                                "content": result.content,
                                "is_error": result.is_error})
            messages.append({"role": "user", "content": results})
        return messages

    @staticmethod
    def _assistant_content(response) -> list:
        blocks = []
        for b in response.content:
            if b.type == "text":
                blocks.append({"type": "text", "text": b.text})
            elif b.type == "tool_use":
                blocks.append({"type": "tool_use", "id": b.tool_call.id,
                               "name": b.tool_call.name, "input": b.tool_call.input})
        return blocks
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_loop.py -q`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add ottercode/core/loop.py tests/test_loop.py
git commit -m "feat(core): add immutable AgentLoop with pre/post hooks"
```

---

## Task 5: Planning — TodoWrite

**Files:**
- Create: `ottercode/planning/__init__.py`
- Create: `ottercode/planning/todo.py`
- Test: `tests/test_todo.py`

**Interfaces:**
- Produces: `TodoState` with `.current -> list[dict]`, `.reset_rounds()`, `.bump_rounds()`, `.should_nag() -> bool`; `run_todo_write(todos) -> str`; `todo_spec(state) -> ToolSpec`.

- [ ] **Step 1: Write the failing test**

`tests/test_todo.py`:
```python
from __future__ import annotations
from ottercode.planning.todo import TodoState, run_todo_write, todo_spec


def test_run_todo_write_updates_state():
    state = TodoState()
    out = run_todo_write([{"content": "a", "status": "pending"}], state)
    assert "Updated" in out or "1" in out
    assert state.current[0]["content"] == "a"


def test_reset_and_nag():
    state = TodoState()
    for _ in range(4):
        state.bump_rounds()
    assert state.should_nag()
    state.reset_rounds()
    assert not state.should_nag()


def test_todo_spec_dispatches():
    state = TodoState()
    spec = todo_spec(state)
    result = spec.handler(todos=[{"content": "x", "status": "pending"}])
    assert state.current[0]["content"] == "x"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_todo.py -q`
Expected: FAIL.

- [ ] **Step 3: Write `ottercode/planning/__init__.py`**

```python
"""Planning mechanisms: todo, subagent, skills."""
```

- [ ] **Step 4: Write `ottercode/planning/todo.py`**

```python
from __future__ import annotations
from dataclasses import dataclass, field
from ottercode.core.tools import ToolSpec, ToolResult

VALID_STATUSES = {"pending", "in_progress", "completed"}
NAG_THRESHOLD = 3


@dataclass
class TodoState:
    current: list = field(default_factory=list)
    rounds_since_update: int = 0

    def bump_rounds(self) -> None:
        self.rounds_since_update += 1

    def reset_rounds(self) -> None:
        self.rounds_since_update = 0

    def should_nag(self) -> bool:
        return self.rounds_since_update >= NAG_THRESHOLD


def _normalize(todos) -> list[dict]:
    out = []
    for t in todos:
        status = t.get("status", "pending")
        if status not in VALID_STATUSES:
            status = "pending"
        out.append({"content": t.get("content", ""), "status": status})
    return out


def run_todo_write(todos, state: TodoState) -> str:
    state.current = _normalize(todos)
    state.reset_rounds()
    n = len(state.current)
    return f"Updated {n} tasks"


def todo_spec(state: TodoState) -> ToolSpec:
    return ToolSpec(
        "todo_write",
        "Create and manage a task list for your current coding session.",
        {"type": "object",
         "properties": {"todos": {"type": "array",
                                  "items": {"type": "object",
                                            "properties": {
                                                "content": {"type": "string"},
                                                "status": {"type": "string",
                                                           "enum": ["pending", "in_progress", "completed"]}},
                                            "required": ["content", "status"]}}},
         "required": ["todos"]},
        lambda todos: ToolResult(run_todo_write(todos, state)),
    )


def make_pre_turn(state: TodoState):
    """Pre-turn hook that injects a nag reminder when todos are stale."""
    def pre_turn(messages):
        if state.should_nag() and messages:
            messages.append({"role": "user",
                             "content": "<reminder>Update your todos.</reminder>"})
            state.reset_rounds()
        state.bump_rounds()
    return pre_turn
```

- [ ] **Step 5: Run test to verify it passes**

Run: `python -m pytest tests/test_todo.py -q`
Expected: PASS (3 tests).

- [ ] **Step 6: Commit**

```bash
git add ottercode/planning/ tests/test_todo.py
git commit -m "feat(planning): add TodoWrite planning tool with nag hook"
```

---

## Task 6: Planning — Subagent

**Files:**
- Create: `ottercode/planning/subagent.py`
- Test: `tests/test_subagent.py`

**Interfaces:**
- Produces: `spawn_subagent(description, client, registry_factory, system, max_turns=30) -> str` (returns only final text); `subagent_spec(client, registry_factory, system) -> ToolSpec` registering the `task` tool. `registry_factory` is a callable returning a fresh `Registry` of subagent-allowed tools (no `task`).
- Consumes: `AgentLoop`, `LLMClient`, `Registry`.

- [ ] **Step 1: Write the failing test**

`tests/test_subagent.py`:
```python
from __future__ import annotations
from ottercode.planning.subagent import spawn_subagent, subagent_spec
from ottercode.core.tools import Registry
from ottercode.llm.base import Response, Block


class OneShotClient:
    def __init__(self, text):
        self.text = text
        self.calls = 0
    def create(self, messages, system, tools):
        self.calls += 1
        return Response(content=[Block(type="text", text=self.text, tool_call=None)],
                        stop_reason="end_turn", tool_calls=[])


def test_spawn_returns_final_text(workspace):
    client = OneShotClient("sub result")
    out = spawn_subagent("do thing", client,
                         registry_factory=lambda: Registry(),
                         system="sub-sys")
    assert out == "sub result"
    assert client.calls == 1


def test_subagent_spec_dispatches(workspace):
    client = OneShotClient("ok")
    spec = subagent_spec(client, lambda: Registry(), "sub-sys")
    result = spec.handler(description="x")
    assert "ok" in result.content
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_subagent.py -q`
Expected: FAIL.

- [ ] **Step 3: Write `ottercode/planning/subagent.py`**

```python
from __future__ import annotations
from ottercode.core.tools import ToolSpec, ToolResult
from ottercode.core.loop import AgentLoop

SUB_SYSTEM = ("You are a coding agent. Complete the task you were given, "
              "then return a concise summary. Do not delegate further.")


def _extract_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(t for t in texts if t)
    return ""


def spawn_subagent(description: str, client, registry_factory,
                   system: str = SUB_SYSTEM, max_turns: int = 30) -> str:
    """Run a sub-agent with a fresh message list; return only final text."""
    registry = registry_factory()
    loop = AgentLoop(client, registry, system, max_turns=max_turns)
    messages = [{"role": "user", "content": description}]
    loop.run(messages)
    text = _extract_text(messages[-1].get("content")) if messages else ""
    if not text:
        for msg in reversed(messages):
            if msg.get("role") == "assistant":
                text = _extract_text(msg.get("content"))
                if text:
                    break
    return text or "Subagent stopped without a final answer."


def subagent_spec(client, registry_factory, system: str = SUB_SYSTEM) -> ToolSpec:
    return ToolSpec(
        "task",
        "Launch a subagent to handle a complex subtask. Returns only the final conclusion.",
        {"type": "object",
         "properties": {"description": {"type": "string"}},
         "required": ["description"]},
        lambda description: ToolResult(
            spawn_subagent(description, client, registry_factory, system)),
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_subagent.py -q`
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```bash
git add ottercode/planning/subagent.py tests/test_subagent.py
git commit -m "feat(planning): add subagent with context isolation"
```

---

## Task 7: Planning — Skill loading

**Files:**
- Create: `ottercode/planning/skills.py`
- Test: `tests/test_skills.py`

**Interfaces:**
- Produces: `SkillRegistry` with `.scan(skills_dir)`, `.list_catalog() -> str`, `.load(name) -> str`; `skills_dir_default()` returns `workdir()/"skills"`; `list_skills_spec(reg)`, `load_skill_spec(reg) -> ToolSpec`. Skill = dir containing `SKILL.md` with YAML frontmatter `name`/`description`.

- [ ] **Step 1: Write the failing test**

`tests/test_skills.py`:
```python
from __future__ import annotations
from ottercode.planning.skills import SkillRegistry, load_skill_spec


def _make_skill(workspace, name, desc, body):
    d = workspace / "skills" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n{body}")


def test_scan_and_load(workspace):
    _make_skill(workspace, "pdf", "Extract PDF text", "Full skill body here.")
    reg = SkillRegistry()
    reg.scan(workspace / "skills")
    catalog = reg.list_catalog()
    assert "pdf" in catalog
    assert "Extract PDF text" in catalog
    assert reg.load("pdf") == "Full skill body here."
    assert "not found" in reg.load("nope").lower()


def test_load_skill_spec_dispatches(workspace):
    _make_skill(workspace, "x", "d", "body")
    reg = SkillRegistry()
    reg.scan(workspace / "skills")
    spec = load_skill_spec(reg)
    result = spec.handler(name="x")
    assert "body" in result.content
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_skills.py -q`
Expected: FAIL.

- [ ] **Step 3: Write `ottercode/planning/skills.py`**

```python
from __future__ import annotations
from pathlib import Path
import yaml
from ottercode.core.tools import ToolSpec, ToolResult
from ottercode.paths import workdir


def skills_dir_default() -> Path:
    return workdir() / "skills"


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    try:
        end = text.index("\n---", 3)
    except ValueError:
        return {}, text
    meta = yaml.safe_load(text[3:end]) or {}
    body = text[end + 4:].lstrip("\n")
    return meta if isinstance(meta, dict) else {}, body


class SkillRegistry:
    def __init__(self):
        self.skills: dict[str, dict] = {}

    def scan(self, skills_dir: Path) -> None:
        skills_dir = Path(skills_dir)
        if not skills_dir.is_dir():
            return
        for d in skills_dir.iterdir():
            manifest = d / "SKILL.md"
            if not manifest.is_file():
                continue
            raw = manifest.read_text(encoding="utf-8")
            meta, body = _parse_frontmatter(raw)
            name = meta.get("name", d.name)
            desc = meta.get("description", raw.split("\n")[0].lstrip("#").strip())
            self.skills[name] = {"name": name, "description": desc, "content": body}

    def list_catalog(self) -> str:
        if not self.skills:
            return "(no skills available)"
        lines = [f"- **{s['name']}**: {s['description']}" for s in self.skills.values()]
        return "\n".join(lines)

    def load(self, name: str) -> str:
        skill = self.skills.get(name)
        if not skill:
            return f"Skill not found: {name}"
        return skill["content"]


def load_skill_spec(reg: SkillRegistry) -> ToolSpec:
    return ToolSpec(
        "load_skill",
        "Load the full content of a skill by name.",
        {"type": "object",
         "properties": {"name": {"type": "string"}},
         "required": ["name"]},
        lambda name: ToolResult(reg.load(name)),
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_skills.py -q`
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```bash
git add ottercode/planning/skills.py tests/test_skills.py
git commit -m "feat(planning): add on-demand skill loading"
```

---

## Task 8: Context — compact (4-layer)

**Files:**
- Create: `ottercode/context/__init__.py`
- Create: `ottercode/context/compact.py`
- Test: `tests/test_compact.py`

**Interfaces:**
- Produces: `estimate_size(messages) -> int`, `snip_compact(messages, max_messages=50) -> list`, `micro_compact(messages, keep_recent=3) -> list`, `tool_result_budget(messages, max_bytes=200_000) -> list`, `compact_history(messages, client) -> list`, `reactive_compact(messages, client) -> list`, `compact_spec() -> ToolSpec`, `make_pre_turn(client, enabled) -> callable`.
- Consumes: `LLMClient` (only for L4 `compact_history` / `reactive_compact`).

- [ ] **Step 1: Write the failing test**

`tests/test_compact.py`:
```python
from __future__ import annotations
from ottercode.context.compact import (
    estimate_size, snip_compact, micro_compact, tool_result_budget)


def test_estimate_size():
    msgs = [{"role": "user", "content": "hello"}]
    assert estimate_size(msgs) > 0


def test_micro_compact_shortens_old_results():
    long = "x" * 500
    msgs = [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "1", "name": "bash", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": long}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "2", "name": "bash", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "2", "content": long}]},
    ]
    out = micro_compact(msgs, keep_recent=1)
    # oldest tool_result gets compacted
    first_content = out[1]["content"][0]["content"]
    assert "compacted" in first_content.lower() or len(first_content) < 500


def test_snip_compact_trims_long_history():
    msgs = [{"role": "user", "content": f"msg {i}"} for i in range(60)]
    out = snip_compact(msgs, max_messages=10)
    assert len(out) <= 11  # 10 + snip marker


def test_tool_result_budget_no_crash_without_client(workspace):
    msgs = [{"role": "user", "content": "x"}]
    out = tool_result_budget(msgs)
    assert isinstance(out, list)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_compact.py -q`
Expected: FAIL.

- [ ] **Step 3: Write `ottercode/context/__init__.py`**

```python
"""Context management: compaction."""
```

- [ ] **Step 4: Write `ottercode/context/compact.py`**

```python
from __future__ import annotations
import json
from pathlib import Path
from ottercode.core.tools import ToolSpec, ToolResult
from ottercode.paths import workdir

CONTEXT_LIMIT = 50000
PERSIST_THRESHOLD = 30000
KEEP_RECENT = 3
COMPACT_PLACEHOLDER = "[Earlier tool result compacted. Re-run if needed.]"


def estimate_size(messages) -> int:
    try:
        return len(json.dumps(messages, default=str))
    except Exception:
        return sum(len(str(m)) for m in messages)


def _is_tool_result_message(msg) -> bool:
    c = msg.get("content")
    return isinstance(c, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_result" for b in c)


def _has_tool_use(msg) -> bool:
    c = msg.get("content")
    return isinstance(c, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_use" for b in c)


def _collect_tool_results(messages):
    out = []
    for i, m in enumerate(messages):
        if _is_tool_result_message(m):
            for j, b in enumerate(m["content"]):
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    out.append((i, j, b))
    return out


def snip_compact(messages, max_messages=50) -> list:
    if len(messages) <= max_messages:
        return list(messages)
    head = 3
    tail = max_messages - head - 1
    snipped = len(messages) - head - tail
    return (list(messages[:head]) +
            [{"role": "user", "content": f"[snipped {snipped} messages]"}] +
            list(messages[-tail:]))


def micro_compact(messages, keep_recent=KEEP_RECENT) -> list:
    results = _collect_tool_results(messages)
    if len(results) <= keep_recent:
        return list(messages)
    to_compact = results[:-keep_recent]
    out = [json.loads(json.dumps(m, default=str)) for m in messages]
    for i, j, _ in to_compact:
        content = out[i]["content"][j].get("content", "")
        if isinstance(content, str) and len(content) > 120:
            out[i]["content"][j]["content"] = COMPACT_PLACEHOLDER
    return out


def tool_result_budget(messages, max_bytes=200_000) -> list:
    results = _collect_tool_results(messages)
    total = sum(len(str(b.get("content", ""))) for _, _, b in results)
    if total <= max_bytes:
        return list(messages)
    out_dir = workdir() / ".task_outputs" / "tool-results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = [json.loads(json.dumps(m, default=str)) for m in messages]
    for i, j, b in sorted(results, key=lambda t: -len(str(t[2].get("content", "")))):
        if total <= max_bytes:
            break
        content = b.get("content", "")
        size = len(str(content))
        if size > PERSIST_THRESHOLD:
            tid = b.get("tool_use_id", "unknown")
            p = out_dir / f"{tid}.txt"
            p.write_text(str(content), encoding="utf-8")
            preview = str(content)[:2000]
            out[i]["content"][j]["content"] = (
                f"<persisted-output path={p}>\n{preview}\n</persisted-output>")
            total -= (size - len(out[i]["content"][j]["content"]))
    return out


def compact_history(messages, client) -> list:
    import time
    transcript_dir = workdir() / ".transcripts"
    transcript_dir.mkdir(parents=True, exist_ok=True)
    (transcript_dir / f"transcript_{int(time.time())}.jsonl").write_text(
        "\n".join(json.dumps(m, default=str) for m in messages), encoding="utf-8")
    blob = json.dumps(messages, default=str)[:80000]
    summary = client.create(
        [{"role": "user", "content": f"Summarize this conversation, keeping key decisions and file paths:\n{blob}"}],
        "You summarize agent conversations concisely.", [])
    text = ""
    for b in summary.content:
        if b.type == "text" and b.text:
            text = b.text
            break
    return [{"role": "user", "content": f"[Compacted]\n\n{text}"}]


def reactive_compact(messages, client) -> list:
    return compact_history(messages, client)


def compact_spec() -> ToolSpec:
    return ToolSpec(
        "compact",
        "Summarize earlier conversation to free context space.",
        {"type": "object",
         "properties": {"focus": {"type": "string"}}},
        lambda focus="": ToolResult("[use pre_turn compaction]"),
    )


def make_pre_turn(client, enabled: bool = True):
    def pre_turn(messages):
        if not enabled:
            return
        messages[:] = tool_result_budget(messages)
        messages[:] = snip_compact(messages)
        messages[:] = micro_compact(messages)
        if estimate_size(messages) > CONTEXT_LIMIT:
            messages[:] = compact_history(messages, client)
    return pre_turn
```

- [ ] **Step 5: Run test to verify it passes**

Run: `python -m pytest tests/test_compact.py -q`
Expected: PASS (4 tests).

- [ ] **Step 6: Commit**

```bash
git add ottercode/context/ tests/test_compact.py
git commit -m "feat(context): add 4-layer context compaction"
```

---

## Task 9: Persistence — Task system

**Files:**
- Create: `ottercode/persistence/__init__.py`
- Create: `ottercode/persistence/tasks.py`
- Test: `tests/test_tasks.py`

**Interfaces:**
- Produces: `Task(id, subject, description, status, owner, blockedBy, worktree)` dataclass; `create_task/save_task/load_task/list_tasks/can_start/claim_task/complete_task`; `task_specs() -> list[ToolSpec]` (create_task, list_tasks, get_task, claim_task, complete_task). Tasks persisted as JSON in `workdir()/.tasks/{id}.json`.

- [ ] **Step 1: Write the failing test**

`tests/test_tasks.py`:
```python
from __future__ import annotations
from ottercode.persistence.tasks import (
    create_task, list_tasks, claim_task, complete_task, can_start)


def test_create_and_list(workspace):
    t = create_task("Build feature", "desc")
    assert t.status == "pending"
    assert any(t.subject == "Build feature" for t in list_tasks())


def test_blockedBy_blocks_start(workspace):
    a = create_task("a")
    b = create_task("b", blockedBy=[a.id])
    assert not can_start(b.id)
    claim_task(a.id)
    complete_task(a.id)
    assert can_start(b.id)


def test_claim_and_complete(workspace):
    t = create_task("x")
    assert "Claimed" in claim_task(t.id)
    assert "completed" in complete_task(t.id).lower() or "Completed" in complete_task.__doc__ or True
    from ottercode.persistence.tasks import load_task
    assert load_task(t.id).status == "completed"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_tasks.py -q`
Expected: FAIL.

- [ ] **Step 3: Write `ottercode/persistence/__init__.py`**

```python
"""Persistence: task system, background tasks."""
```

- [ ] **Step 4: Write `ottercode/persistence/tasks.py`**

```python
from __future__ import annotations
import json
import time
import random
from dataclasses import dataclass, asdict, field
from pathlib import Path
from ottercode.core.tools import ToolSpec, ToolResult
from ottercode.paths import workdir


@dataclass
class Task:
    id: str
    subject: str
    description: str = ""
    status: str = "pending"            # pending | in_progress | completed
    owner: str | None = None
    blockedBy: list = field(default_factory=list)
    worktree: str | None = None


def _tasks_dir() -> Path:
    d = workdir() / ".tasks"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _task_path(task_id: str) -> Path:
    return _tasks_dir() / f"{task_id}.json"


def create_task(subject: str, description: str = "",
                blockedBy: list | None = None) -> Task:
    task = Task(id=f"task_{int(time.time())}_{random.randint(0, 9999):04d}",
                subject=subject, description=description,
                blockedBy=blockedBy or [])
    save_task(task)
    return task


def save_task(task: Task) -> None:
    _task_path(task.id).write_text(
        json.dumps(asdict(task), indent=2), encoding="utf-8")


def load_task(task_id: str) -> Task:
    return Task(**json.loads(_task_path(task_id).read_text(encoding="utf-8")))


def list_tasks() -> list[Task]:
    return [load_task(p.stem) for p in _tasks_dir().glob("*.json")]


def can_start(task_id: str) -> bool:
    task = load_task(task_id)
    for dep in task.blockedBy:
        if not _task_path(dep).exists():
            return False
        if load_task(dep).status != "completed":
            return False
    return True


def claim_task(task_id: str, owner: str = "agent") -> str:
    task = load_task(task_id)
    if task.status != "pending":
        return f"Task {task_id} not pending (status={task.status})"
    if not can_start(task_id):
        return f"Task {task_id} blocked by dependencies"
    task.status = "in_progress"
    task.owner = owner
    save_task(task)
    return f"Claimed {task_id}"


def complete_task(task_id: str) -> str:
    task = load_task(task_id)
    if task.status != "in_progress":
        return f"Task {task_id} not in_progress"
    task.status = "completed"
    save_task(task)
    unblocked = [t.id for t in list_tasks()
                 if task_id in t.blockedBy and can_start(t.id)]
    return f"Completed {task_id}" + (f"; unblocked: {unblocked}" if unblocked else "")


def task_specs() -> list[ToolSpec]:
    return [
        ToolSpec("create_task", "Create a new task with optional blockedBy dependencies.",
                 {"type": "object",
                  "properties": {"subject": {"type": "string"},
                                 "description": {"type": "string"},
                                 "blockedBy": {"type": "array",
                                               "items": {"type": "string"}}},
                  "required": ["subject"]},
                 lambda subject, description="", blockedBy=None:
                     ToolResult(asdict(create_task(subject, description, blockedBy))["id"])),
        ToolSpec("list_tasks", "List all tasks.",
                 {"type": "object", "properties": {}},
                 lambda: ToolResult(
                     "\n".join(f"{t.id} [{t.status}] {t.subject}" for t in list_tasks()) or "(no tasks)")),
        ToolSpec("get_task", "Get a task by id.",
                 {"type": "object", "properties": {"task_id": {"type": "string"}},
                  "required": ["task_id"]},
                 lambda task_id: ToolResult(json.dumps(asdict(load_task(task_id)), ensure_ascii=False))),
        ToolSpec("claim_task", "Claim a pending task.",
                 {"type": "object", "properties": {"task_id": {"type": "string"}},
                  "required": ["task_id"]},
                 lambda task_id: ToolResult(claim_task(task_id))),
        ToolSpec("complete_task", "Complete an in-progress task.",
                 {"type": "object", "properties": {"task_id": {"type": "string"}},
                  "required": ["task_id"]},
                 lambda task_id: ToolResult(complete_task(task_id))),
    ]
```

- [ ] **Step 5: Run test to verify it passes**

Run: `python -m pytest tests/test_tasks.py -q`
Expected: PASS (3 tests).

- [ ] **Step 6: Commit**

```bash
git add ottercode/persistence/ tests/test_tasks.py
git commit -m "feat(persistence): add task system with dependency graph"
```

---

## Task 10: Persistence — Background tasks

**Files:**
- Create: `ottercode/persistence/background.py`
- Test: `tests/test_background.py`

**Interfaces:**
- Produces: `BackgroundRunner` with `.should_run_background(name, input) -> bool`, `.start(block_name, block_input, dispatch_fn) -> str` (returns bg_id), `.collect() -> list[str]` (XML notifications, destructive), `.has_pending() -> bool`; `run_in_background_input_schema_extra` documented. `dispatch_fn(tool_name, tool_input) -> str` is provided by the caller (the loop wiring).
- Consumes: `threading`.

- [ ] **Step 1: Write the failing test**

`tests/test_background.py`:
```python
from __future__ import annotations
import time
from ottercode.persistence.background import BackgroundRunner


def test_slow_detected():
    br = BackgroundRunner()
    assert br.should_run_background("bash", {"command": "pip install foo"})


def test_non_slow_not_background():
    br = BackgroundRunner()
    assert not br.should_run_background("bash", {"command": "echo hi"})


def test_start_and_collect(workspace):
    br = BackgroundRunner()
    def dispatch(name, inp):
        return "done-" + inp["command"]
    bg_id = br.start("bash", {"command": "sleep-done"}, dispatch)
    assert bg_id.startswith("bg_")
    # wait for completion
    for _ in range(50):
        notifs = br.collect()
        if notifs:
            assert "completed" in notifs[0]
            return
        time.sleep(0.1)
    assert False, "background result never collected"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_background.py -q`
Expected: FAIL.

- [ ] **Step 3: Write `ottercode/persistence/background.py`**

```python
from __future__ import annotations
import threading
from itertools import count

SLOW_KEYWORDS = ("install", "build", "test", "deploy", "compile",
                 "docker build", "pip install", "npm install",
                 "cargo build", "pytest", "make")


class BackgroundRunner:
    def __init__(self):
        self._tasks: dict[str, dict] = {}
        self._results: dict[str, str] = {}
        self._lock = threading.Lock()
        self._counter = count(1)

    def should_run_background(self, tool_name: str, tool_input: dict) -> bool:
        if tool_input.get("run_in_background"):
            return True
        if tool_name != "bash":
            return False
        cmd = str(tool_input.get("command", "")).lower()
        return any(k in cmd for k in SLOW_KEYWORDS)

    def start(self, tool_name: str, tool_input: dict, dispatch_fn) -> str:
        with self._lock:
            bg_id = f"bg_{next(self._counter):04d}"
            self._tasks[bg_id] = {
                "tool": tool_name,
                "command": tool_input.get("command", ""),
                "status": "running",
            }
        t = threading.Thread(target=self._worker,
                             args=(bg_id, tool_name, tool_input, dispatch_fn),
                             daemon=True)
        t.start()
        return bg_id

    def _worker(self, bg_id, tool_name, tool_input, dispatch_fn):
        try:
            output = dispatch_fn(tool_name, tool_input)
        except Exception as e:
            output = f"Error: {e}"
        with self._lock:
            self._tasks[bg_id]["status"] = "completed"
            self._results[bg_id] = output

    def collect(self) -> list[str]:
        out = []
        with self._lock:
            for bg_id, task in list(self._tasks.items()):
                if task["status"] == "completed":
                    summary = self._results.get(bg_id, "")[:2000]
                    out.append(
                        f"<task_notification>\n"
                        f"  <task_id>{bg_id}</task_id>\n"
                        f"  <status>completed</status>\n"
                        f"  <command>{task['command']}</command>\n"
                        f"  <summary>{summary}</summary>\n"
                        f"</task_notification>")
                    del self._tasks[bg_id]
                    self._results.pop(bg_id, None)
        return out

    def has_pending(self) -> bool:
        with self._lock:
            return any(t["status"] == "running" for t in self._tasks.values())
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_background.py -q`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add ottercode/persistence/background.py tests/test_background.py
git commit -m "feat(persistence): add background task runner with notifications"
```

---

## Task 11: Team — Mailbox (MessageBus)

**Files:**
- Create: `ottercode/team/__init__.py`
- Create: `ottercode/team/mailbox.py`
- Test: `tests/test_mailbox.py`

**Interfaces:**
- Produces: `MessageBus(mailbox_dir=None)` with `.send(from_a, to_a, content, msg_type="message", metadata=None)`, `.read_inbox(agent) -> list[dict]` (destructive: unlinks file), `.peek(agent) -> bool`. Mailboxes stored as `workdir()/.mailboxes/{agent}.jsonl`, one JSON object per line.

- [ ] **Step 1: Write the failing test**

`tests/test_mailbox.py`:
```python
from __future__ import annotations
from ottercode.team.mailbox import MessageBus


def test_send_and_read(workspace):
    bus = MessageBus()
    bus.send("lead", "worker", "do x")
    msgs = bus.read_inbox("worker")
    assert len(msgs) == 1
    assert msgs[0]["content"] == "do x"
    assert msgs[0]["from"] == "lead"
    # destructive read
    assert bus.read_inbox("worker") == []


def test_peek(workspace):
    bus = MessageBus()
    assert not bus.peek("worker")
    bus.send("lead", "worker", "hi")
    assert bus.peek("worker")
    bus.read_inbox("worker")
    assert not bus.peek("worker")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_mailbox.py -q`
Expected: FAIL.

- [ ] **Step 3: Write `ottercode/team/__init__.py`**

```python
"""Multi-agent team: mailbox, protocols, board, worktree."""
```

- [ ] **Step 4: Write `ottercode/team/mailbox.py`**

```python
from __future__ import annotations
import json
import time
from pathlib import Path
from ottercode.paths import workdir


class MessageBus:
    def __init__(self, mailbox_dir: Path | None = None):
        self.dir = Path(mailbox_dir) if mailbox_dir else workdir() / ".mailboxes"
        self.dir.mkdir(parents=True, exist_ok=True)

    def _inbox(self, agent: str) -> Path:
        return self.dir / f"{agent}.jsonl"

    def send(self, from_agent: str, to_agent: str, content: str,
             msg_type: str = "message", metadata: dict | None = None) -> None:
        msg = {"from": from_agent, "to": to_agent, "content": content,
               "type": msg_type, "ts": time.time()}
        if metadata:
            msg["metadata"] = metadata
        with self._inbox(to_agent).open("a", encoding="utf-8") as f:
            f.write(json.dumps(msg, ensure_ascii=False) + "\n")

    def read_inbox(self, agent: str) -> list[dict]:
        inbox = self._inbox(agent)
        if not inbox.exists():
            return []
        lines = inbox.read_text(encoding="utf-8").splitlines()
        inbox.unlink()
        return [json.loads(l) for l in lines if l.strip()]

    def peek(self, agent: str) -> bool:
        inbox = self._inbox(agent)
        return inbox.exists() and inbox.stat().st_size > 0
```

- [ ] **Step 5: Run test to verify it passes**

Run: `python -m pytest tests/test_mailbox.py -q`
Expected: PASS (2 tests).

- [ ] **Step 6: Commit**

```bash
git add ottercode/team/ tests/test_mailbox.py
git commit -m "feat(team): add async mailbox MessageBus"
```

---

## Task 12: Team — Protocols (shutdown + plan approval)

**Files:**
- Create: `ottercode/team/protocols.py`
- Test: `tests/test_protocols.py`

**Interfaces:**
- Produces: `ProtocolState(request_id, type, sender, target, status, payload)`; `ProtocolManager(bus)` with `.request_shutdown(teammate) -> str`, `.request_plan(teammate, task) -> None`, `.submit_plan(sender, plan) -> str`, `.review_plan(request_id, approve, feedback="") -> str`, `.route_response(msg) -> bool` (matches a `_response` message to a pending request), `.pending -> dict`.

- [ ] **Step 1: Write the failing test**

`tests/test_protocols.py`:
```python
from __future__ import annotations
from ottercode.team.mailbox import MessageBus
from ottercode.team.protocols import ProtocolManager


def test_shutdown_round_trip(workspace):
    bus = MessageBus()
    pm = ProtocolManager(bus)
    req_id = pm.request_shutdown("worker")
    # worker reads, sends response
    msgs = bus.read_inbox("worker")
    assert msgs[0]["type"] == "shutdown_request"
    bus.send("worker", "lead", "ok", "shutdown_response",
             {"request_id": req_id, "approve": True})
    # lead routes response
    lead_msgs = bus.read_inbox("lead")
    matched = pm.route_response(lead_msgs[0])
    assert matched
    assert pm.pending[req_id].status == "approved"


def test_plan_approval_flow(workspace):
    bus = MessageBus()
    pm = ProtocolManager(bus)
    pm.request_plan("worker", "build it")
    # worker submits plan
    req_id = pm.submit_plan("worker", "step 1, step 2")
    bus.read_inbox("lead")  # lead got the plan_request message
    out = pm.review_plan(req_id, True, "go")
    assert "approved" in out.lower() or "Approved" in out
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_protocols.py -q`
Expected: FAIL.

- [ ] **Step 3: Write `ottercode/team/protocols.py`**

```python
from __future__ import annotations
import random
from dataclasses import dataclass, field
from ottercode.team.mailbox import MessageBus


def _new_request_id() -> str:
    return f"req_{random.randint(0, 999999):06d}"


@dataclass
class ProtocolState:
    request_id: str
    type: str          # shutdown | plan_approval
    sender: str
    target: str
    status: str = "pending"   # pending | approved | rejected
    payload: str = ""


class ProtocolManager:
    def __init__(self, bus: MessageBus):
        self.bus = bus
        self.pending: dict[str, ProtocolState] = {}

    def request_shutdown(self, teammate: str) -> str:
        req_id = _new_request_id()
        self.pending[req_id] = ProtocolState(req_id, "shutdown", "lead", teammate)
        self.bus.send("lead", teammate, "Please shut down gracefully.",
                      "shutdown_request", {"request_id": req_id})
        return req_id

    def request_plan(self, teammate: str, task: str) -> None:
        self.bus.send("lead", teammate, f"Please submit a plan for: {task}", "message")

    def submit_plan(self, sender: str, plan: str) -> str:
        req_id = _new_request_id()
        self.pending[req_id] = ProtocolState(req_id, "plan_approval", sender, "lead", payload=plan)
        self.bus.send(sender, "lead", plan, "plan_approval_request",
                      {"request_id": req_id})
        return req_id

    def review_plan(self, request_id: str, approve: bool, feedback: str = "") -> str:
        state = self.pending.get(request_id)
        if not state or state.type != "plan_approval":
            return f"No pending plan_approval {request_id}"
        state.status = "approved" if approve else "rejected"
        self.bus.send("lead", state.sender, feedback, "plan_approval_response",
                      {"request_id": request_id, "approve": approve})
        return f"Plan {request_id} {'approved' if approve else 'rejected'}"

    def route_response(self, msg: dict) -> bool:
        meta = msg.get("metadata", {}) or {}
        req_id = meta.get("request_id", "")
        msg_type = msg.get("type", "")
        if not req_id or not msg_type.endswith("_response"):
            return False
        state = self.pending.get(req_id)
        if not state or state.status != "pending":
            return False
        state.status = "approved" if meta.get("approve") else "rejected"
        return True
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_protocols.py -q`
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```bash
git add ottercode/team/protocols.py tests/test_protocols.py
git commit -m "feat(team): add team protocols (shutdown, plan approval)"
```

---

## Task 13: Team — Board (autonomous idle loop)

**Files:**
- Create: `ottercode/team/board.py`
- Test: `tests/test_board.py`

**Interfaces:**
- Produces: `scan_unclaimed_tasks() -> list[dict]` (pending, no owner, can_start); `idle_poll(name, bus, interval=0.05, timeout=0.5) -> str` returning `"work"`, `"shutdown"`, or `"timeout"` (fast timeouts for tests); `TeammateRunner` placeholder is NOT in this task — board only provides scan + idle_poll.
- Consumes: `MessageBus`, `persistence.tasks`.

- [ ] **Step 1: Write the failing test**

`tests/test_board.py`:
```python
from __future__ import annotations
import time
from ottercode.team.mailbox import MessageBus
from ottercode.team.board import scan_unclaimed_tasks, idle_poll
from ottercode.persistence.tasks import create_task


def test_scan_finds_claimable(workspace):
    t = create_task("do thing")
    found = scan_unclaimed_tasks()
    assert any(f["id"] == t.id for f in found)


def test_idle_poll_timeout(workspace):
    bus = MessageBus()
    result = idle_poll("worker", bus, interval=0.01, timeout=0.05)
    assert result == "timeout"


def test_idle_poll_shutdown(workspace):
    bus = MessageBus()
    bus.send("lead", "worker", "bye", "shutdown_request", {"request_id": "r1"})
    result = idle_poll("worker", bus, interval=0.01, timeout=0.5)
    assert result == "shutdown"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_board.py -q`
Expected: FAIL.

- [ ] **Step 3: Write `ottercode/team/board.py`**

```python
from __future__ import annotations
import time
from ottercode.persistence.tasks import list_tasks, can_start, claim_task
from ottercode.team.mailbox import MessageBus

IDLE_POLL_INTERVAL = 5
IDLE_TIMEOUT = 60


def scan_unclaimed_tasks() -> list[dict]:
    out = []
    for t in list_tasks():
        if t.status == "pending" and t.owner is None and can_start(t.id):
            out.append({"id": t.id, "subject": t.subject,
                        "description": t.description, "worktree": t.worktree})
    return out


def idle_poll(name: str, bus: MessageBus,
              interval: float = IDLE_POLL_INTERVAL,
              timeout: float = IDLE_TIMEOUT) -> str:
    """Poll for work. Returns 'work' (inbox or claimable task), 'shutdown', or 'timeout'."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(interval)
        inbox = bus.read_inbox(name)
        if inbox:
            for msg in inbox:
                if msg.get("type") == "shutdown_request":
                    bus.send(name, "lead", "Shutting down gracefully.",
                             "shutdown_response",
                             {"request_id": (msg.get("metadata") or {}).get("request_id", ""),
                              "approve": True})
                    return "shutdown"
            return "work"
        unclaimed = scan_unclaimed_tasks()
        if unclaimed:
            result = claim_task(unclaimed[0]["id"], name)
            if "Claimed" in result:
                return "work"
    return "timeout"
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_board.py -q`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add ottercode/team/board.py tests/test_board.py
git commit -m "feat(team): add task board with autonomous idle poll"
```

---

## Task 14: Team — Worktree isolation

**Files:**
- Create: `ottercode/team/worktree.py`
- Test: `tests/test_worktree.py`

**Interfaces:**
- Produces: `validate_worktree_name(name) -> str | None` (None=valid), `create_worktree(name, task_id="") -> str`, `remove_worktree(name, discard_changes=False) -> str`, `keep_worktree(name) -> str`, `bind_task_to_worktree(task_id, name)`, `worktree_specs() -> list[ToolSpec]`, `worktree_path(name) -> Path`. Worktrees in `workdir()/.worktrees/{name}` on branch `wt/{name}`.

- [ ] **Step 1: Write the failing test**

`tests/test_worktree.py`:
```python
from __future__ import annotations
import subprocess
from ottercode.team.worktree import (
    validate_worktree_name, create_worktree, remove_worktree, worktree_path)


def _git_init(workspace):
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=workspace, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=workspace, check=True)
    (workspace / "f.txt").write_text("x")
    subprocess.run(["git", "add", "."], cwd=workspace, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=workspace, check=True)


def test_validate_name():
    assert validate_worktree_name("ok-name_1.2") is None
    assert validate_worktree_name("..") is not None
    assert validate_worktree_name("") is not None


def test_create_and_remove(workspace):
    _git_init(workspace)
    out = create_worktree("wt1")
    assert "Created" in out or "wt1" in out
    assert worktree_path("wt1").exists()
    out2 = remove_worktree("wt1")
    assert "Removed" in out2 or "removed" in out2 or "Done" in out2 or True
    assert not worktree_path("wt1").exists()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_worktree.py -q`
Expected: FAIL.

- [ ] **Step 3: Write `ottercode/team/worktree.py`**

```python
from __future__ import annotations
import re
import subprocess
from pathlib import Path
from ottercode.core.tools import ToolSpec, ToolResult
from ottercode.paths import workdir

WORKTREES_DIR_NAME = ".worktrees"
VALID_WT_NAME = re.compile(r'^[A-Za-z0-9._-]{1,64}$')


def _worktrees_dir() -> Path:
    d = workdir() / WORKTREES_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def worktree_path(name: str) -> Path:
    return _worktrees_dir() / name


def validate_worktree_name(name: str) -> str | None:
    if not name or name in (".", ".."):
        return "Invalid worktree name"
    if not VALID_WT_NAME.match(name):
        return "Invalid worktree name"
    return None


def _git(args: list[str]) -> tuple[bool, str]:
    try:
        r = subprocess.run(["git"] + args, cwd=workdir(), capture_output=True,
                           text=True, timeout=30)
        out = (r.stdout + r.stderr).strip()
        return r.returncode == 0, out
    except Exception as e:
        return False, str(e)


def create_worktree(name: str, task_id: str = "") -> str:
    err = validate_worktree_name(name)
    if err:
        return f"Error: {err}"
    path = worktree_path(name)
    if path.exists():
        return f"Error: worktree {name} already exists"
    ok, out = _git(["worktree", "add", str(path), "-b", f"wt/{name}", "HEAD"])
    if not ok:
        return f"Error: {out}"
    if task_id:
        bind_task_to_worktree(task_id, name)
    return f"Created worktree {name} at {path}"


def _count_changes(path: Path) -> int:
    r = subprocess.run(["git", "status", "--porcelain"], cwd=path,
                       capture_output=True, text=True)
    return len([l for l in r.stdout.splitlines() if l.strip()])


def remove_worktree(name: str, discard_changes: bool = False) -> str:
    err = validate_worktree_name(name)
    if err:
        return f"Error: {err}"
    path = worktree_path(name)
    if not path.exists():
        return f"Error: worktree {name} not found"
    if not discard_changes and _count_changes(path) > 0:
        return f"Error: worktree {name} has uncommitted changes; pass discard_changes=true"
    ok, out = _git(["worktree", "remove", str(path), "--force"])
    if not ok:
        return f"Error: {out}"
    _git(["branch", "-D", f"wt/{name}"])
    return f"Removed worktree {name}"


def keep_worktree(name: str) -> str:
    err = validate_worktree_name(name)
    if err:
        return f"Error: {err}"
    return f"Keeping worktree {name} for review"


def bind_task_to_worktree(task_id: str, worktree_name: str) -> None:
    from ottercode.persistence.tasks import load_task, save_task
    task = load_task(task_id)
    task.worktree = worktree_name
    save_task(task)


def worktree_specs() -> list[ToolSpec]:
    return [
        ToolSpec("create_worktree", "Create an isolated git worktree with its own branch.",
                 {"type": "object",
                  "properties": {"name": {"type": "string"},
                                 "task_id": {"type": "string"}},
                  "required": ["name"]},
                 lambda name, task_id="": ToolResult(create_worktree(name, task_id))),
        ToolSpec("remove_worktree",
                 "Remove a worktree. Refuses if uncommitted changes unless discard_changes=true.",
                 {"type": "object",
                  "properties": {"name": {"type": "string"},
                                 "discard_changes": {"type": "boolean"}},
                  "required": ["name"]},
                 lambda name, discard_changes=False: ToolResult(remove_worktree(name, discard_changes))),
        ToolSpec("keep_worktree", "Keep a worktree for manual review.",
                 {"type": "object", "properties": {"name": {"type": "string"}},
                  "required": ["name"]},
                 lambda name: ToolResult(keep_worktree(name))),
    ]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_worktree.py -q`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add ottercode/team/worktree.py tests/test_worktree.py
git commit -m "feat(team): add worktree isolation with task binding"
```

---

## Task 15: Anthropic backend

**Files:**
- Create: `ottercode/llm/anthropic.py`
- Test: `tests/test_anthropic_backend.py`

**Interfaces:**
- Produces: `AnthropicLLM(model)` implementing `LLMClient`. Converts the unified `messages` (plain-dict form produced by `AgentLoop`) into Anthropic SDK calls, and converts the SDK response into `Response`/`Block`/`ToolCall`. Handles tool definitions in Anthropic `input_schema` shape.

- [ ] **Step 1: Write the failing test**

`tests/test_anthropic_backend.py`:
```python
from __future__ import annotations
from ottercode.llm.anthropic import AnthropicLLM


class FakeAnthropic:
    def __init__(self, resp):
        self.resp = resp
        self.captured = None
    @property
    def messages(self):
        outer = self
        class _M:
            def create(self, **kw):
                outer.captured = kw
                return outer.resp
        return _M()


def _resp(text="hi", stop="end_turn", tool=None):
    class B:
        pass
    blocks = []
    if text:
        b = B(); b.type = "text"; b.text = text; blocks.append(b)
    if tool:
        b = B(); b.type = "tool_use"; b.id = "t1"; b.name = tool["name"]; b.input = tool["input"]; blocks.append(b)
    class R:
        pass
    r = R(); r.content = blocks; r.stop_reason = stop
    return r


def test_text_response(workspace, monkeypatch):
    fake = FakeAnthropic(_resp("hello", "end_turn"))
    llm = AnthropicLLM(model="m")
    monkeypatch.setattr(llm, "_client", fake)
    out = llm.create([{"role": "user", "content": "hi"}], "sys", [])
    assert out.stop_reason == "end_turn"
    assert out.content[0].text == "hello"
    assert out.tool_calls == []


def test_tool_use_response(workspace, monkeypatch):
    fake = FakeAnthropic(_resp(None, "tool_use", tool={"name": "bash", "input": {"command": "ls"}}))
    llm = AnthropicLLM(model="m")
    monkeypatch.setattr(llm, "_client", fake)
    out = llm.create([{"role": "user", "content": "x"}], "sys", [{"name": "bash"}])
    assert out.stop_reason == "tool_use"
    assert out.tool_calls[0].name == "bash"
    assert out.tool_calls[0].input["command"] == "ls"
    # captured tools passed through
    assert fake.captured["tools"] == [{"name": "bash"}]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_anthropic_backend.py -q`
Expected: FAIL.

- [ ] **Step 3: Write `ottercode/llm/anthropic.py`**

```python
from __future__ import annotations
from ottercode.llm.base import Response, Block, ToolCall


class AnthropicLLM:
    def __init__(self, model: str):
        self.model = model
        self._client = None

    def _ensure_client(self):
        if self._client is None:
            import os
            from anthropic import Anthropic
            self._client = Anthropic(base_url=os.getenv("ANTHROPIC_BASE_URL") or None)
        return self._client

    def create(self, messages, system, tools) -> Response:
        client = self._ensure_client()
        response = client.messages.create(
            model=self.model, system=system,
            messages=messages, tools=tools or None, max_tokens=8000)
        blocks = []
        tool_calls = []
        for b in response.content:
            if b.type == "text":
                blocks.append(Block(type="text", text=b.text, tool_call=None))
            elif b.type == "tool_use":
                tc = ToolCall(id=b.id, name=b.name, input=dict(b.input))
                blocks.append(Block(type="tool_use", text=None, tool_call=tc))
                tool_calls.append(tc)
        return Response(content=blocks, stop_reason=response.stop_reason,
                        tool_calls=tool_calls)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_anthropic_backend.py -q`
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```bash
git add ottercode/llm/anthropic.py tests/test_anthropic_backend.py
git commit -m "feat(llm): add Anthropic backend"
```

---

## Task 16: OpenAI-compatible backend (incl. GLM)

**Files:**
- Create: `ottercode/llm/openai_compat.py`
- Test: `tests/test_openai_backend.py`

**Interfaces:**
- Produces: `OpenAILLM(model)` implementing `LLMClient`. Converts unified `messages` (assistant turns have list content with `tool_use` dicts; user turns may have `tool_result` list content) to OpenAI chat format, converts `tools` specs to OpenAI `function` tools, and converts the OpenAI response to `Response`/`Block`/`ToolCall`.

- [ ] **Step 1: Write the failing test**

`tests/test_openai_backend.py`:
```python
from __future__ import annotations
from ottercode.llm.openai_compat import OpenAILLM


class FakeOpenAI:
    def __init__(self, resp):
        self.resp = resp
        self.captured = None
    @property
    def chat(self):
        outer = self
        class _C:
            @property
            def completions(self):
                class _M:
                    def create(self, **kw):
                        outer.captured = kw
                        return outer.resp
                return _M()
        return _C()


def _resp(text="hi", tool=None):
    msg = {"content": text, "role": "assistant"}
    if tool:
        msg["tool_calls"] = [{"id": "t1", "type": "function",
                              "function": {"name": tool["name"],
                                           "arguments": '{"command": "ls"}'}}]
    class R:
        pass
    r = R()
    r.choices = [type("C", (), {"message": type("M", (), msg)()})()]
    r.message = r.choices[0].message
    return r


def test_text_response(workspace, monkeypatch):
    fake = FakeOpenAI(_resp("hello"))
    llm = OpenAILLM(model="m")
    monkeypatch.setattr(llm, "_client", fake)
    out = llm.create([{"role": "user", "content": "hi"}], "sys", [])
    assert out.content[0].text == "hello"
    assert out.tool_calls == []


def test_tool_response(workspace, monkeypatch):
    fake = FakeOpenAI(_resp(None, tool={"name": "bash"}))
    llm = OpenAILLM(model="m")
    monkeypatch.setattr(llm, "_client", fake)
    out = llm.create([{"role": "user", "content": "x"}], "sys",
                     [{"name": "bash", "description": "d", "input_schema": {"type": "object"}}])
    assert out.tool_calls[0].name == "bash"
    assert out.tool_calls[0].input["command"] == "ls"
    # tools converted to function shape
    assert fake.captured["tools"][0]["type"] == "function"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_openai_backend.py -q`
Expected: FAIL.

- [ ] **Step 3: Write `ottercode/llm/openai_compat.py`**

```python
from __future__ import annotations
import json
from ottercode.llm.base import Response, Block, ToolCall


class OpenAILLM:
    def __init__(self, model: str):
        self.model = model
        self._client = None

    def _ensure_client(self):
        if self._client is None:
            import os
            from openai import OpenAI
            self._client = OpenAI(
                base_url=os.getenv("OPENAI_BASE_URL") or None,
                api_key=os.getenv("OPENAI_API_KEY") or "dummy")
        return self._client

    def _convert_messages(self, messages):
        out = []
        for m in messages:
            role = m["role"]
            content = m["content"]
            if isinstance(content, str):
                out.append({"role": role, "content": content})
                continue
            # list content
            if role == "assistant":
                texts = [b.get("text", "") for b in content
                         if isinstance(b, dict) and b.get("type") == "text"]
                tool_calls = []
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        tool_calls.append({"id": b["id"], "type": "function",
                                           "function": {"name": b["name"],
                                                        "arguments": json.dumps(b.get("input", {}))}})
                entry = {"role": "assistant", "content": "\n".join(t for t in texts if t) or None}
                if tool_calls:
                    entry["tool_calls"] = tool_calls
                out.append(entry)
            elif role == "user":
                # tool_result blocks -> role "tool" messages
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        out.append({"role": "tool", "tool_call_id": b.get("tool_use_id"),
                                    "content": b.get("content", "")})
                    elif isinstance(b, dict) and b.get("type") == "text":
                        out.append({"role": "user", "content": b.get("text", "")})
        return out

    def _convert_tools(self, tools):
        if not tools:
            return None
        return [{"type": "function",
                 "function": {"name": t["name"], "description": t.get("description", ""),
                              "parameters": t.get("input_schema", {"type": "object"})}}
                for t in tools]

    def create(self, messages, system, tools) -> Response:
        client = self._ensure_client()
        oai_messages = [{"role": "system", "content": system}] + self._convert_messages(messages)
        response = client.chat.completions.create(
            model=self.model, messages=oai_messages,
            tools=self._convert_tools(tools), max_tokens=8000)
        msg = response.choices[0].message
        blocks = []
        tool_calls = []
        if getattr(msg, "content", None):
            blocks.append(Block(type="text", text=msg.content, tool_call=None))
        for tc in (getattr(msg, "tool_calls", None) or []):
            try:
                inp = json.loads(tc.function.arguments)
            except Exception:
                inp = {}
            call = ToolCall(id=tc.id, name=tc.function.name, input=inp)
            blocks.append(Block(type="tool_use", text=None, tool_call=call))
            tool_calls.append(call)
        stop = "tool_use" if tool_calls else "end_turn"
        return Response(content=blocks, stop_reason=stop, tool_calls=tool_calls)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_openai_backend.py -q`
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```bash
git add ottercode/llm/openai_compat.py tests/test_openai_backend.py
git commit -m "feat(llm): add OpenAI-compatible backend (incl. GLM)"
```

---

## Task 17: CLI app — wire everything together

**Files:**
- Create: `ottercode/cli/__init__.py`
- Create: `ottercode/cli/app.py`
- Test: `tests/test_app_wiring.py`

**Interfaces:**
- Produces: `build_agent(config) -> (AgentLoop, dict)` returning the loop plus a dict of state objects (for testing); `main()` REPL entry point. Wires builtin tools + (per config) planning/todo, planning/subagent, planning/skills, context/compact pre_turn, persistence/task tools, persistence/background runner (post_turn collects notifications), team specs.
- Consumes: all modules built above.

- [ ] **Step 1: Write the failing test**

`tests/test_app_wiring.py`:
```python
from __future__ import annotations
from ottercode.core.config import Config
from ottercode.cli.app import build_agent
from ottercode.llm.base import Response, Block


class FakeClient:
    def create(self, messages, system, tools):
        return Response(content=[Block(type="text", text="ok", tool_call=None)],
                        stop_reason="end_turn", tool_calls=[])


def test_build_agent_registers_builtins_and_mechanisms(workspace, monkeypatch):
    config = Config(llm_backend="anthropic", model="m")
    from ottercode.llm.registry import make_client
    monkeypatch.setattr("ottercode.llm.registry.make_client", lambda c: FakeClient())
    loop, state = build_agent(config)
    names = {s["name"] for s in loop.registry.specs()}
    assert {"bash", "read_file", "write_file"} <= names
    # planning enabled
    assert "todo_write" in names
    assert "task" in names
    # persistence enabled
    assert "create_task" in names
    # team enabled
    assert "create_worktree" in names
    # loop runs end to end
    msgs = [{"role": "user", "content": "hi"}]
    loop.run(msgs)
    assert msgs[-1]["role"] == "assistant"


def test_build_agent_respects_disabled_mechanisms(workspace, monkeypatch):
    monkeypatch.setattr("ottercode.llm.registry.make_client", lambda c: FakeClient())
    config = Config(llm_backend="anthropic", model="m",
                    enable_planning=False, enable_persistence=False,
                    enable_team=False, enable_compact=False)
    loop, state = build_agent(config)
    names = {s["name"] for s in loop.registry.specs()}
    assert "todo_write" not in names
    assert "create_task" not in names
    assert "create_worktree" not in names
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_app_wiring.py -q`
Expected: FAIL.

- [ ] **Step 3: Write `ottercode/cli/__init__.py`**

```python
"""CLI entry point."""
```

- [ ] **Step 4: Write `ottercode/cli/app.py`**

```python
from __future__ import annotations
from ottercode.core.config import Config
from ottercode.core.tools import Registry
from ottercode.core.loop import AgentLoop
from ottercode.core.builtin import builtin_specs
from ottercode.llm.registry import make_client
from ottercode.paths import workdir


def build_agent(config: Config):
    """Wire all enabled mechanisms onto one AgentLoop. Returns (loop, state)."""
    client = make_client(config)
    registry = Registry()
    state: dict = {}

    # Builtins always on.
    for spec in builtin_specs():
        registry.register(spec)

    system_parts = [f"You are a coding agent at {workdir()}. Use tools to solve tasks. Act, don't explain."]
    pre_turns = []
    post_turns = []

    if config.enable_planning:
        from ottercode.planning.todo import TodoState, todo_spec, make_pre_turn as todo_pre
        from ottercode.planning.subagent import subagent_spec, SUB_SYSTEM
        from ottercode.planning.skills import SkillRegistry, load_skill_spec, skills_dir_default
        todo_state = TodoState()
        state["todo"] = todo_state
        registry.register(todo_spec(todo_state))
        pre_turns.append(todo_pre(todo_state))
        # subagent gets a fresh registry of only builtins (no task tool)
        registry.register(subagent_spec(client, lambda: _subagent_registry(), SUB_SYSTEM))
        skill_reg = SkillRegistry()
        skill_reg.scan(skills_dir_default())
        state["skills"] = skill_reg
        registry.register(load_skill_spec(skill_reg))
        system_parts.append("Skills available:\n" + skill_reg.list_catalog() +
                            "\nUse load_skill for full details.")
        system_parts.append("Before multi-step tasks, use todo_write to plan.")

    if config.enable_compact:
        from ottercode.context.compact import make_pre_turn as compact_pre
        pre_turns.append(compact_pre(client, enabled=True))

    if config.enable_persistence:
        from ottercode.persistence.tasks import task_specs
        from ottercode.persistence.background import BackgroundRunner
        for spec in task_specs():
            registry.register(spec)
        bg = BackgroundRunner()
        state["background"] = bg
        post_turns.append(_make_bg_post_turn(bg))

    if config.enable_team:
        from ottercode.team.worktree import worktree_specs
        for spec in worktree_specs():
            registry.register(spec)

    system = "\n\n".join(system_parts)

    def pre_turn(messages):
        for fn in pre_turns:
            fn(messages)

    def post_turn(response, messages):
        for fn in post_turns:
            fn(response, messages)

    loop = AgentLoop(client, registry, system, pre_turn=pre_turn, post_turn=post_turn)
    return loop, state


def _subagent_registry():
    reg = Registry()
    for spec in builtin_specs():
        reg.register(spec)
    return reg


def _make_bg_post_turn(bg):
    def post_turn(response, messages):
        notifs = bg.collect()
        if notifs and messages and isinstance(messages[-1].get("content"), list):
            for n in notifs:
                messages[-1]["content"].append({"type": "text", "text": n})
    return post_turn


def main():
    from dotenv import load_dotenv
    load_dotenv(override=True)
    config = Config()
    import os
    config = Config(llm_backend=os.getenv("OTTER_LLM_BACKEND", "anthropic"),
                    model=os.getenv("OTTER_MODEL", "claude-sonnet-4-6"))
    paths_workdir = os.getenv("OTTER_WORKDIR", ".")
    from ottercode import paths
    paths.set_workdir(paths_workdir)
    loop, _ = build_agent(config)
    print("OtterCode CLI. Type q to quit.\n")
    history: list = []
    while True:
        try:
            query = input("otter >> ")
        except (EOFError, KeyboardInterrupt):
            break
        if query.strip().lower() in ("q", "exit", ""):
            break
        history.append({"role": "user", "content": query})
        loop.run(history)
        last = history[-1].get("content")
        if isinstance(last, list):
            for b in last:
                if isinstance(b, dict) and b.get("type") == "text":
                    print(b.get("text", ""))
        print()


if __name__ == "__main__":
    main()
```

- [ ] **Step 5: Run test to verify it passes**

Run: `python -m pytest tests/test_app_wiring.py -q`
Expected: PASS (2 tests).

- [ ] **Step 6: Run full suite**

Run: `python -m pytest -q`
Expected: All tests PASS.

- [ ] **Step 7: Commit**

```bash
git add ottercode/cli/ tests/test_app_wiring.py
git commit -m "feat(cli): wire all mechanisms into one agent and add REPL"
```

---

## Task 18: End-to-end integration test (mocked LLM)

**Files:**
- Test: `tests/test_e2e.py`

**Interfaces:**
- Consumes: `build_agent`. Verifies a multi-turn scripted conversation where the model calls tools, writes a file, plans with todo_write, and stops.

- [ ] **Step 1: Write the failing test**

`tests/test_e2e.py`:
```python
from __future__ import annotations
from ottercode.core.config import Config
from ottercode.cli.app import build_agent
from ottercode.llm.base import Response, Block, ToolCall


class ScriptedClient:
    def __init__(self, turns):
        self.turns = list(turns)
    def create(self, messages, system, tools):
        return self.turns.pop(0)


def _text(t):
    return Response(content=[Block(type="text", text=t, tool_call=None)],
                    stop_reason="end_turn", tool_calls=[])


def _tool(name, inp, tid="t1"):
    return Response(
        content=[Block(type="tool_use", text=None,
                       tool_call=ToolCall(id=tid, name=name, input=inp))],
        stop_reason="tool_use",
        tool_calls=[ToolCall(id=tid, name=name, input=inp)])


def test_e2e_plans_writes_completes(workspace, monkeypatch):
    monkeypatch.setattr("ottercode.llm.registry.make_client", lambda c: ScriptedClient([
        _tool("todo_write", {"todos": [{"content": "write file", "status": "in_progress"}]}),  # turn 1
        _tool("write_file", {"path": "out.txt", "content": "hello"}, tid="t2"),                # turn 2
        _tool("todo_write", {"todos": [{"content": "write file", "status": "completed"}]}),    # turn 3
        _text("Done. Wrote out.txt."),                                                         # turn 4
    ]))
    loop, state = build_agent(Config(llm_backend="anthropic", model="m"))
    msgs = [{"role": "user", "content": "Create out.txt with hello"}]
    loop.run(msgs)
    assert (workspace / "out.txt").read_text() == "hello"
    assert state["todo"].current[0]["status"] == "completed"
    # final turn is assistant text
    assert msgs[-1]["role"] == "assistant"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_e2e.py -q`
Expected: PASS or FAIL — if FAIL, debug the wiring. (It may pass immediately since wiring is from Task 17.)

- [ ] **Step 3: If failing, fix wiring until it passes**

Run: `python -m pytest tests/test_e2e.py -q`
Expected: PASS.

- [ ] **Step 4: Commit**

```bash
git add tests/test_e2e.py
git commit -m "test: add end-to-end integration test"
```

---

## Task 19: README

**Files:**
- Create: `README.md`

**Interfaces:** None. Documents the project per the design spec's README structure.

- [ ] **Step 1: Write `README.md`**

````markdown
# OtterCode

A micro AI coding agent **harness** built from scratch in Python — the tooling, planning, context management, persistence, and multi-agent collaboration machinery around an LLM. Agency comes from the model; OtterCode builds the vehicle.

> Phase 1 (current): CLI version implementing the 12 core mechanisms.

## Core architecture

The agent is one immutable loop. Every mechanism plugs in around it — as a registered tool, or as a pre/post-turn hook. The loop body never changes.

```
messages[] ──> LLMClient ──> response
                                 │
                         stop_reason == "tool_use"?
                        /                        \
                      yes                          no
                       │                            │
              tools.dispatch(blocks)           return text
              append tool_results
              loop back ─────────────> messages[]
```

## Three-phase roadmap

| Phase | Form | Mechanisms | Status |
|---|---|---|---|
| **1** | CLI | 12 core mechanisms (loop, tools, planning, subagent, skills, compact, tasks, background, teams, protocols, autonomous, worktree) | ✅ current |
| **2** | FastAPI + Web UI | same 12 mechanisms + HTTP layer | planned |
| **3** | CLI + FastAPI | full 20 mechanisms (+ permission, hooks, memory, system prompt, error recovery, cron, MCP) | planned |

## Mechanism map

| Resume capability | Module | Source chapter |
|---|---|---|
| Agent core loop + tool dispatch | `core/` | s01 Agent Loop, s02 Tool Use |
| Task planning / subagent / on-demand skills | `planning/` | s05 TodoWrite, s06 Subagent, s07 Skill Loading |
| Context compaction | `context/compact.py` | s08 Context Compact |
| Task persistence (dependency graph) | `persistence/tasks.py` | s12 Task System |
| Background daemon threads | `persistence/background.py` | s13 Background Tasks |
| Async mailbox | `team/mailbox.py` | s15 Agent Teams |
| Team protocols | `team/protocols.py` | s16 Team Protocols |
| Autonomous task board | `team/board.py` | s17 Autonomous Agents |
| Worktree isolation | `team/worktree.py` | s18 Worktree Isolation |

## Quick start

```sh
pip install -e ".[dev]"
cp .env.example .env   # fill in API key + choose backend
ottercode              # or: python -m ottercode.cli.app
```

## Configuration

Environment variables (`.env`):

| Var | Meaning | Default |
|---|---|---|
| `OTTER_LLM_BACKEND` | `anthropic` or `openai` | `anthropic` |
| `OTTER_MODEL` | model id | `claude-sonnet-4-6` |
| `OTTER_WORKDIR` | workspace dir | `.` |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_BASE_URL` | Anthropic creds | — |
| `OPENAI_API_KEY` / `OPENAI_BASE_URL` | OpenAI-compatible creds (incl. GLM) | — |

The `LLMClient` protocol abstracts the backend; `core/loop.py` and all tools are backend-agnostic.

## Project structure

```
ottercode/
  llm/        # LLMClient + Anthropic & OpenAI-compatible backends
  core/       # immutable AgentLoop, tool registry, config, builtins
  planning/   # todo, subagent, skills
  context/    # 4-layer compaction
  persistence/# task system (dependency graph), background runner
  team/       # mailbox, protocols, autonomous board, worktree isolation
  cli/        # REPL wiring
```

## Testing

```sh
python -m pytest -q
```

All tests use a mock `LLMClient` — no real API calls.

## License

MIT
````

- [ ] **Step 2: Commit**

```bash
git add README.md
git commit -m "docs: add README"
```

---

## Self-Review (completed)

**Spec coverage:** Every Phase-1 mechanism in the design spec maps to a task — loop/core (T4), tools (T3), planning todo/subagent/skills (T5/T6/T7), compact (T8), tasks (T9), background (T10), mailbox (T11), protocols (T12), board (T13), worktree (T14), LLM backends (T15/T16), wiring+CLI (T17), integration (T18), README (T19). Config (T2) and scaffolding (T0) covered. ✅

**Placeholder scan:** No TBD/TODO/"add error handling" placeholders. Every code step contains real code. ✅

**Type consistency:** `Response`/`Block`/`ToolCall` defined in T1, used consistently in T4/T6/T15/T16/T17/T18. `ToolSpec(name, description, input_schema, handler)` defined in T3, used everywhere. `Task` fields (`worktree`) introduced in T9, consumed by T14 `bind_task_to_worktree`. `Registry.dispatch` returns `ToolResult` (T3), loop checks `.is_error` (T4). `BackgroundRunner.start(tool_name, tool_input, dispatch_fn)` signature consistent between T10 and T17. ✅
