# OtterCode 总架构

> OtterCode 是一个微型 AI 编码代理（coding agent）的 **harness** 实现——围绕 LLM 构建的工具、规划、上下文管理、持久化与多 Agent 协作机制。Agency 来自模型，OtterCode 造的是载具。

本文是各机制文档的总纲。每个机制的详细讲解见 `docs/modules/` 下的对应文件。

---

## 一、核心理念：模型 + Harness

一个能干活的 agent 产品 = **模型 + Harness**，缺一不可。

- **Agency（感知、推理、行动的能力）来自模型训练**，不是外部代码编排出来的。你不可能通过堆叠 if-else / 节点图 / 提示词链"编"出 agency。
- **Harness 是模型在特定领域工作所需要的一切**：工具、知识、观察、行动接口、权限。

```
Harness = Tools + Knowledge + Observation + Action Interfaces + Permissions
```

OtterCode 造的是**编程用的 harness**：IDE、终端、文件系统。循环属于 agent（模型），机制属于 harness（OtterCode）。

---

## 二、项目中枢：不可变的 Agent Loop

整个系统的核心是 `ottercode/core/loop.py` 里的 `AgentLoop.run()`——一个 while 循环，三阶段始终不变：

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

循环只做三件事：**调 LLM、判断是否要执行工具、把结果塞回 messages**。所有 20 个机制都是这个循环周围的**可插拔扩展**，循环本体在三个 Phase 里一字不改。

```python
# ottercode/core/loop.py (核心结构)
def run(self, messages):
    for _ in range(self.max_turns):
        if self.pre_turn: self.pre_turn(messages)           # 每轮 LLM 调用前
        response = self.client.create(messages, system, tools)  # (可被 llm_call_wrapper 包裹)
        messages.append({"role": "assistant", "content": ...})
        if self.post_turn: self.post_turn(response, messages)  # 每轮 assistant 后
        if response.stop_reason != "tool_use": return messages
        for tc in response.tool_calls:
            if self.pre_tool_use: ...                       # 每次工具调用前
            result = self.registry.dispatch(tc.name, tc.input)
            if self.post_tool_use: self.post_tool_use(tc, result)  # 每次工具调用后
            results.append(...)
        messages.append({"role": "user", "content": results})
```

---

## 三、机制的 6 个挂载点

所有机制通过以下 6 个挂载点接入循环，**不写进循环里**：

| 挂载点 | 时机 | 代表机制 |
|---|---|---|
| **注册工具** | 模型主动调用 | bash/read/write、todo_write、task、create_task、cron 工具、connect_mcp |
| **pre_turn 钩子** | 每轮 LLM 调用前 | TodoWrite 催更、上下文压缩、Memory 注入、Cron 注入 |
| **post_turn 钩子** | 每轮 assistant 后 | 后台任务通知收集、Memory 提取 |
| **pre_tool_use 钩子** | 每次工具调用前 | 权限检查、PreToolUse hooks |
| **post_tool_use 钩子** | 每次工具调用后 | PostToolUse hooks（日志、大输出告警） |
| **llm_call_wrapper** | 包住 LLM 调用 | Error Recovery（重试 / 反应式压缩） |

**关键性质**：所有钩子默认 `None`，不传时循环行为与无机制时完全一致（零回归）。`cli/app.py::build_agent` 按 `Config` flag 决定挂哪些。

---

## 四、20 个机制总览

按学习路径分 6 组，对应参考课程的 s01-s20。

### 第一组：让 Agent 能动手（基础）
| # | 机制 | 模块 | 挂载点 | 文档 |
|---|---|---|---|---|
| 01 | Agent Loop | `core/loop.py` | (中枢) | [01-agent-loop.md](./01-agent-loop.md) |
| 02 | Tool Use | `core/tools.py` + `core/builtin.py` | 注册工具 | [02-tool-use.md](./02-tool-use.md) |
| — | LLM 抽象层 | `llm/` | (基础设施) | [llm-backend.md](./llm-backend.md) |

### 第二组：做复杂任务（规划）
| # | 机制 | 模块 | 挂载点 | 文档 |
|---|---|---|---|---|
| 05 | TodoWrite | `planning/todo.py` | 工具 + pre_turn | [05-todo-write.md](./05-todo-write.md) |
| 06 | Subagent | `planning/subagent.py` | 工具 | [06-subagent.md](./06-subagent.md) |
| 07 | Skill Loading | `planning/skills.py` | 工具 | [07-skill-loading.md](./07-skill-loading.md) |

### 第三组：记住和恢复（上下文与持久化）
| # | 机制 | 模块 | 挂载点 | 文档 |
|---|---|---|---|---|
| 08 | Context Compact | `context/compact.py` | pre_turn | [08-context-compact.md](./08-context-compact.md) |
| 09 | Memory | `context/memory.py` | pre_turn + post_turn | [09-memory.md](./09-memory.md) |
| 10 | System Prompt | `context/prompt.py` | (系统字符串) | [10-system-prompt.md](./10-system-prompt.md) |

### 第四组：让任务长期运行（持久化）
| # | 机制 | 模块 | 挂载点 | 文档 |
|---|---|---|---|---|
| 12 | Task System | `persistence/tasks.py` | 工具 | [12-task-system.md](./12-task-system.md) |
| 13 | Background Tasks | `persistence/background.py` | post_turn | [13-background-tasks.md](./13-background-tasks.md) |
| 14 | Cron Scheduler | `persistence/cron.py` | 工具 + pre_turn + 守护线程 | [14-cron-scheduler.md](./14-cron-scheduler.md) |

### 第五组：让多个 Agent 协作（团队）
| # | 机制 | 模块 | 挂载点 | 文档 |
|---|---|---|---|---|
| 15 | Agent Teams (Mailbox) | `team/mailbox.py` | (通信层) | [15-agent-teams.md](./15-agent-teams.md) |
| 16 | Team Protocols | `team/protocols.py` | (协议层) | [16-team-protocols.md](./16-team-protocols.md) |
| 17 | Autonomous Agents | `team/board.py` | (自治循环) | [17-autonomous-agents.md](./17-autonomous-agents.md) |
| 18 | Worktree Isolation | `team/worktree.py` | 工具 | [18-worktree-isolation.md](./18-worktree-isolation.md) |

### 第六组：安全与扩展（Phase 3）
| # | 机制 | 模块 | 挂载点 | 文档 |
|---|---|---|---|---|
| 03 | Permission | `permissions.py` | pre_tool_use | [03-permission.md](./03-permission.md) |
| 04 | Hooks | `hooks.py` | pre/post_tool_use | [04-hooks.md](./04-hooks.md) |
| 11 | Error Recovery | `errors.py` | llm_call_wrapper | [11-error-recovery.md](./11-error-recovery.md) |
| 19 | MCP Plugin | `mcp.py` | 工具 | [19-mcp-plugin.md](./19-mcp-plugin.md) |

### HTTP 层（Phase 2）
| 机制 | 模块 | 文档 |
|---|---|---|
| FastAPI + Web UI | `api/` | [api-http-layer.md](./api-http-layer.md) |

### 合体
| 机制 | 模块 | 文档 |
|---|---|---|
| Comprehensive Wiring (s20) | `cli/app.py` | [20-comprehensive.md](./20-comprehensive.md) |

---

## 五、双 LLM 后端

`LLMClient` 协议抽象了后端，循环和工具完全不认具体 SDK：

```
ottercode/llm/
  base.py          # LLMClient Protocol + Response/Block/ToolCall
  anthropic.py     # 原生 tool_use，透传
  openai_compat.py # OpenAI 兼容(含GLM)，messages/tools 格式互转
  registry.py      # 按 config.llm_backend 选后端
```

详见 [llm-backend.md](./llm-backend.md)。

---

## 六、三阶段演进

| Phase | 形态 | 机制范围 | 核心改动 |
|---|---|---|---|
| 1 | CLI | 12 机制 | 建 `ottercode/` 包 + 不可变循环 |
| 2 | FastAPI + Web UI | 同 12 机制 + HTTP 层 | 加 `api/` + `web/`，核心零改动 |
| 3 | CLI + FastAPI | 全 20 机制 | 循环加 3 个可选钩子，机制按 flag 注入 |

每一阶段都不破坏前一阶段：循环控制流三阶段未变，Phase 3 的新 flag 全默认 False（零回归）。

---

## 七、阅读建议

1. 先读本文（总架构）。
2. 按 [01-agent-loop.md](./01-agent-loop.md) → [02-tool-use.md](./02-tool-use.md) → [llm-backend.md](./llm-backend.md) 理解地基。
3. 再按组读：规划 → 上下文 → 持久化 → 团队 → 安全扩展。
4. 最后读 [20-comprehensive.md](./20-comprehensive.md) 看所有机制如何归到一个循环。
