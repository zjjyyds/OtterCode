# OtterCode

A micro AI coding agent **harness** built from scratch in Python — the tooling, planning, context management, persistence, and multi-agent collaboration machinery around an LLM. Agency comes from the model; OtterCode builds the vehicle.

> Phase 3 (current): CLI + FastAPI with 20 mechanisms. Phases 1 (CLI, 12 core mechanisms) and 2 (FastAPI + Web UI) are complete; Phase 3 adds 8 safety/context mechanisms.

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
| **1** | CLI | 12 core mechanisms (loop, tools, planning, subagent, skills, compact, tasks, background, teams, protocols, autonomous, worktree) | ✅ done |
| **2** | FastAPI + Web UI | same 12 mechanisms + HTTP layer | ✅ done |
| **3** | CLI + FastAPI | full 20 mechanisms (+ permission, hooks, memory, system prompt, error recovery, cron, MCP) | ✅ current |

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

> Note: the background task runner (`persistence/background.py`) is implemented and unit-tested; wiring it into the live agent loop (so slow bash commands are auto-backgrounded) is planned for Phase 2.

## Phase 3 mechanisms

Eight additional mechanisms layer onto the same immutable loop, each gated by a `Config` flag (and the matching `OTTER_ENABLE_*` env var). **All default off** — with no flags set, behavior is identical to Phase 1/2 (zero regression). The flags are additive and independent; `build_agent` wires each into the loop only when its flag is on.

| Mechanism | Flag | Module | How it attaches |
|---|---|---|---|
| Permission checking | `enable_permissions` | `permissions.py` | `PermissionChecker` registered as a `PreToolUse` hook on a `HookBus` — denies destructive commands and path escapes |
| Hook bus | `enable_hooks` | `hooks.py` | `HookBus` exposes `.as_pre_tool_use()` / `.as_post_tool_use()` wired around each tool dispatch |
| Memory | `enable_memory` | `context/memory.py` | pre-turn loads relevant memories, post-turn extracts/consolidates durable memories |
| System prompt assembly | `enable_system_prompt` | `context/prompt.py` | replaces the static system string with `get_system_prompt` over the live tool catalog + memories |
| Error recovery | `enable_error_recovery` | `errors.py` | `llm_call_wrapper` retries with reactive compaction and model fallback on context-length errors |
| Cron scheduling | `enable_cron` | `persistence/cron.py` | registers `schedule_cron`/`list_crons`/`cancel_cron` tools, a cron pre-turn, and starts the scheduler thread |
| MCP | `enable_mcp` | `mcp.py` | registers a `connect_mcp` tool + `MCPRegistry` to load external tool servers |
| Comprehensive wiring | (this task, s20) | `cli/app.py` | `build_agent` injects all of the above per flag; Phase 1/2 injection unchanged |

`enable_permissions` implies a `HookBus`, so it works even without `enable_hooks`. The `OTTER_ENABLE_*` env vars (`OTTER_ENABLE_PERMISSIONS`, `OTTER_ENABLE_HOOKS`, `OTTER_ENABLE_MEMORY`, `OTTER_ENABLE_SYSTEM_PROMPT`, `OTTER_ENABLE_ERROR_RECOVERY`, `OTTER_ENABLE_CRON`, `OTTER_ENABLE_MCP`) all default off.

## Quick start

```sh
pip install -e ".[dev]"
cp .env.example .env   # fill in API key + choose backend
ottercode              # or: python -m ottercode.cli.app
```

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