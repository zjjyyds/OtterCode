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

> Note: the background task runner (`persistence/background.py`) is implemented and unit-tested; wiring it into the live agent loop (so slow bash commands are auto-backgrounded) is planned for Phase 2.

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