# OtterCode 设计文档

> 微型 AI 编码代理（coding agent）的 harness 实现。用 Python 从零构建围绕 LLM 的工具、规划、上下文管理、持久化与多 Agent 协作机制。
>
> 不是教程，是一个可运行、可配置、可扩展的 agent 工程。

---

## 1. 项目定位与三阶段路线

OtterCode 把「模型 + Harness」拆开：模型是驾驶者，harness 是载具。本项目造载具——围绕 LLM 构建工具、知识、上下文、持久化与协作机制，让模型在编码任务中高效工作。

三阶段路线：

| 阶段 | 形态 | 机制范围 | 来源 |
|---|---|---|---|
| **Phase 1** | CLI | 旧版 12 节机制 | 旧 s01-s12 → 新 s01/s02/s05/s06/s07/s08/s12/s13/s15/s16/s17/s18 |
| **Phase 2** | FastAPI + Web UI | 同 Phase 1 的 12 节机制，加 HTTP 层 | Phase 1 + API/前端 |
| **Phase 3** | CLI + FastAPI | 全部 20 节机制（补 s03/s04/s09/s10/s11/s14/s19/s20） | 新 20 章 |

阶段间关系：Phase 1 是核心 `ottercode/` 包，Phase 2 在其上加 `api/`（FastAPI）和 `web/`（前端），Phase 3 扩展包内模块并补齐 8 个新机制。每个 phase 复用同一个 `ottercode/` 核心，不推倒重来。

旧 12 章 → 新 20 章对应关系：

| 旧 12 章 | 新 20 章 | 主题 |
|---|---|---|
| 旧 s01 | 新 s01 | Agent Loop |
| 旧 s02 | 新 s02 | Tool Use |
| 旧 s03 | 新 s05 | TodoWrite |
| 旧 s04 | 新 s06 | Subagent |
| 旧 s05 | 新 s07 | Skill Loading |
| 旧 s06 | 新 s08 | Context Compact |
| 旧 s07 | 新 s12 | Task System |
| 旧 s08 | 新 s13 | Background Tasks |
| 旧 s09 | 新 s15 | Agent Teams |
| 旧 s10 | 新 s16 | Team Protocols |
| 旧 s11 | 新 s17 | Autonomous Agents |
| 旧 s12 | 新 s18 | Worktree Isolation |
| 新增 | s03、s04、s09、s10、s11、s14、s19、s20 | Permission、Hooks、Memory、System Prompt、Error Recovery、Cron、MCP、Comprehensive |

---

## 2. 包结构与模块切分

`ottercode/` 核心包按关注点分组，每个模块对应简历一条或多条 bullet，importable、可独立测试、可组合。CLI/配置按 phase 决定启用哪些机制。

```
ottercode/
  llm/
    base.py          # LLMClient 抽象接口（messages + tool_use 协议）
    anthropic.py     # Anthropic 后端（原生 tool_use）
    openai_compat.py # OpenAI 兼容后端（含 GLM），tool_use 格式适配
    registry.py      # 按配置选后端
  core/
    loop.py          # agent 主循环（while + stop_reason 分发）
    tools.py         # Tool 基类 + TOOL_HANDLERS 注册表 + 并发分发
    builtin.py       # Bash / read / write / edit 等内置工具
    config.py        # 全局配置：后端、模型、启用哪些机制
  planning/
    todo.py          # TodoWrite 任务规划（先列步骤后执行）
    subagent.py      # 子 Agent：fresh messages[] 上下文隔离
    skills.py        # Skill 按需加载（manifest + 用到才注入）
  context/
    compact.py       # 上下文压缩（snip/micro/budget/auto 四层）
    memory.py        # 记忆：筛选/提取/整理（Phase 3，s09）
    prompt.py        # System Prompt 运行时组装（Phase 3，s10）
  persistence/
    tasks.py         # Task System：TaskRecord + 依赖图 + 磁盘 CRUD
    background.py    # 后台守护线程：慢操作异步 + 完成通知注入
    cron.py          # 定时调度（Phase 3，s14）
  team/
    mailbox.py       # 异步邮箱：收件箱 + MessageBus
    board.py         # 任务板：自主认领 + 自组织
    worktree.py      # Worktree 工作区隔离：任务-目录绑定
    protocols.py     # 队友间请求-回复格式约定
  cli/
    app.py           # CLI 入口（Phase 1）
  api/
    server.py        # FastAPI（Phase 2）
  errors.py          # 错误恢复：token 升级/fallback/重试（Phase 3，s11）
  permissions.py     # 权限治理（Phase 3，s03）
  hooks.py           # Pre/PostToolUse 扩展点（Phase 3，s04）
  mcp.py             # MCP 插件接入工具池（Phase 3，s19）
```

对应简历 bullet：

- 「核心循环与工具分发」→ `core/`
- 「任务规划、子代理、技能按需加载」→ `planning/`
- 「上下文压缩与任务持久化、后台守护线程」→ `context/compact` + `persistence/`
- 「邮箱协议、任务板自主认领、Worktree 隔离」→ `team/`

Phase 标注的模块（memory/prompt/cron/permissions/hooks/mcp/errors）在 Phase 1/2 不实现，到 Phase 3 再建——YAGNI。

---

## 3. 核心架构与数据流

### Agent 主循环（`core/loop.py`）—— 项目中枢，永不变形

```
messages[] ──> LLMClient ──> response
                                 │
                         stop_reason == "tool_use"?
                        /                        \
                      yes                          no
                       │                            │
              tools.dispatch(blocks)           返回文本
              append tool_results
              loop back ─────────────> messages[]
```

循环只做三件事：调 LLM、判断是否要执行工具、把结果塞回 messages。所有机制都是这个循环周围的可插拔扩展，循环本体在三个 phase 里始终不变。

### 机制如何挂上去（不写进循环里）

| 机制 | 接入点 | 方式 |
|---|---|---|
| 工具分发 | 循环内 `stop_reason==tool_use` 分支 | `tools.TOOL_HANDLERS` 注册表，新工具注册不改循环 |
| 规划/子代理/技能 | 作为工具注册 | `todo`、`dispatch_subagent`、`load_skill` 本身就是 tool，模型主动调用 |
| 上下文压缩 | 循环每轮前 | `compact` 检查 token 占用，超阈值压缩历史 |
| 任务持久化 | 循环每轮后 | `tasks` 把目标/进度落盘，断点重启时回灌 |
| 后台任务 | 作为工具注册 | `run_background` 起守护线程，完成后通知注入下一轮 |
| 邮箱/任务板/Worktree | team agent 各自跑一个循环 | 多循环实例通过 `mailbox` 异步通信 |

### LLM Client 抽象（双后端切换关键）

```python
class LLMClient(Protocol):
    def create(self, messages, system, tools) -> Response:
        # Response 统一为 {content, stop_reason, tool_calls}
        ...
```

- `anthropic.py`：原生 messages + tool_use，直接透传
- `openai_compat.py`：把统一格式 ↔ OpenAI tool_call 格式互转，兼容 GLM
- `registry.py` 按 `config.llm_backend` 选实现，循环和工具只认 `LLMClient`，不认具体后端

### 配置驱动启用机制（`core/config.py`）

```python
@dataclass
class Config:
    llm_backend: str        # "anthropic" | "openai"
    model: str
    enable_planning: bool   # Phase 1
    enable_persistence: bool
    enable_team: bool
    enable_compact: bool
    # Phase 3 再加 enable_permissions / hooks / mcp ...
```

Phase 1 默认全开 12 节机制；CLI 启动读配置，循环据此决定挂哪些扩展。这让「逐步叠加机制」变成配置项，而非文件增减。

### 错误处理

LLM 调用失败重试 N 次；工具执行异常捕获后作为 `tool_result`（is_error=true）回灌给模型让其自纠，不崩循环。完整 error recovery（s11）留 Phase 3。

---

## 4. 三阶段落地计划

### Phase 1 — CLI 版（旧 12 节机制）

1. 建包骨架：`llm/`（双后端 Client + registry）、`core/`（loop + tools + config + builtin 工具）、`cli/app.py`
2. `planning/`：todo 规划、subagent、skill 按需加载 —— 各注册为工具
3. `context/compact.py`：四层压缩策略
4. `persistence/`：task system（依赖图 + 磁盘 CRUD）、background 守护线程
5. `team/`：mailbox、board 自主认领、worktree 隔离、protocols
6. CLI 入口：读配置 → 组装循环 → 交互式 REPL，能跑一个真实编码任务
7. 测试：每个模块单测（mock LLM），跑通一个端到端 demo

### Phase 2 — FastAPI + Web UI（同 12 节机制）

1. `api/server.py`：FastAPI 包住 `ottercode/` 核心，暴露会话/消息/工具结果为 SSE 流
2. 端点：创建会话、发消息（流式回）、查任务/团队状态
3. `web/`：最小前端（可纯静态 + 少量 JS），展示对话 + 工具调用流 + 任务板
4. CLI 与 API 共用同一个 `ottercode/`，零核心改动，只加传输层
5. 测试：API 端点测试 + 一个浏览器端到端流程

### Phase 3 — 20 节机制（CLI + FastAPI）

1. 补 `permissions.py`（s03 权限治理）、`hooks.py`（s04 Pre/PostToolUse）
2. 补 `context/memory.py`（s09）、`context/prompt.py`（s10 运行时组装）
3. 补 `errors.py`（s11 完整错误恢复：token 升级/fallback 模型）
4. 补 `persistence/cron.py`（s14 定时调度）
5. 补 `mcp.py`（s19 MCP 插件接工具池）
6. `s20 合体`：所有机制归到同一循环，做一次完整集成与回归测试
7. 更新 README 架构演进图与机制对照表

每阶段交付物：可运行代码 + 该阶段测试通过 + README 对应章节更新。Phase 之间不破坏前一阶段。

---

## 5. README 结构（工程实现型）

1. 项目简介（一段：微型 AI 编码代理 harness）
2. 核心架构（agent loop + 机制挂载图）
3. 三阶段路线表
4. 机制对照（简历 bullet ↔ 模块 ↔ 来源章节）
5. 快速开始（安装/配置/CLI 与 API 用法）
6. 配置项说明
7. 项目结构树
8. 测试与运行

---

## 6. 技术栈

- Python 3.10+
- LLM：Anthropic SDK（anthropic 后端）+ OpenAI 兼容 SDK（openai/glmaic 后端）
- CLI：标准库 argparse / 交互式 REPL（Phase 1）
- API：FastAPI + Uvicorn + SSE（Phase 2）
- 前端：静态 HTML + 少量 JS（Phase 2，最小可用）
- 配置：python-dotenv + YAML
- 测试：pytest + mock LLM
