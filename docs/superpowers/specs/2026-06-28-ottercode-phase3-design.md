# OtterCode Phase 3 设计文档

> Phase 3 补齐 8 个新机制（权限 / Hooks / Memory / System Prompt / Error Recovery / Cron / MCP / s20 合体），把 OtterCode 从 12 机制扩展到完整 20 机制。Phase 1（CLI）+ Phase 2（FastAPI+Web UI）已完成。

---

## 1. 循环扩展点（核心架构改动）

OtterCode 的定义性约束是「循环主体永不变形」——机制通过工具注册 + pre_turn/post_turn 挂载。但 Phase 3 的权限/Hooks/Error Recovery 需要在**工具调用前后**和 **LLM 调用处**插入逻辑，而当前循环只有 pre_turn/post_turn（每轮一次，不包 LLM 调用，不 per-tool）。

**方案：给 `AgentLoop` 加三个可选钩子，循环 `run()` 在对应位置调用它们（若存在）。循环的控制流（while 循环、stop_reason 判断、tool_use 分发、append 结果）一字不改，只是在三个既有位置插入钩子调用。**

```python
class AgentLoop:
    def __init__(self, ...,
                 pre_tool_use=None,     # (tool_call: ToolCall) -> str | None  ; 返回非None=拒绝原因
                 post_tool_use=None,    # (tool_call: ToolCall, result: ToolResult) -> None
                 llm_call_wrapper=None) # (call_fn, messages) -> Response  ; 包住 client.create
```

三个插入点（都在现有代码的既有位置，不新增分支结构）：

| 钩子 | 插入位置 | 用途 |
|---|---|---|
| `pre_tool_use(tc)` | `registry.dispatch(tc.name, tc.input)` **之前** | 权限检查 / PreToolUse hooks；返回非 None 字符串 → 跳过 dispatch，直接作为 `is_error=true` 的 tool_result 回灌 |
| `post_tool_use(tc, result)` | `dispatch` **之后** | PostToolUse hooks（日志、大输出告警） |
| `llm_call_wrapper(call_fn, messages)` | 包住 `self.client.create(...)` | Error Recovery：重试 / fallback 模型 / reactive_compact；不传则直接 `call_fn(messages)` |

**关键性质：** 三个钩子全部默认 `None`，不传时循环行为与 Phase 1/2 完全一致（零回归）。`cli/app.py` 的 `build_agent` 在 Phase 3 根据新 Config flag 决定是否注入。循环只提供挂载点，具体逻辑在各机制模块里——保持「机制不写死在循环里」。

---

## 2. 8 个机制如何挂载

每个机制 = 一个模块 + 在 `build_agent` 里按 Config flag 注入。所有机制都通过第 1 节的挂载点或现有工具注册/pre_turn 接入。

| 机制 | 模块 | 挂载方式 | 来源 |
|---|---|---|---|
| **权限 s03** | `ottercode/permissions.py` | `PermissionChecker`（deny list + 规则 + 工作区逃逸检查）→ 作为 Hooks 的一个 PreToolUse hook | s03 |
| **Hooks s04** | `ottercode/hooks.py` | `HookBus`（`PreToolUse`/`PostToolUse`/`UserPromptSubmit`/`Stop` 事件）+ `register_hook`/`trigger_hooks`；`build_agent` 把 `pre_tool_use`/`post_tool_use` 各 trigger 一次 | s04 |
| **Memory s09** | `ottercode/context/memory.py` | 三子系统（select/extract/consolidate）写 `.memory/`；`build_system` 注入索引到 system prompt；pre_turn 调 `load_memories` 注入相关记忆到最新 user 轮；post_turn 调 `extract_memories`+`consolidate` | s09 |
| **System Prompt s10** | `ottercode/context/prompt.py` | `assemble_system_prompt(context)` 运行时按段拼接（identity/tools/workspace/memory），带缓存；`build_agent` 用它替换硬编码 system 字符串 | s10 |
| **Error Recovery s11** | `ottercode/errors.py` | `RecoveryState` + `with_retry` + `reactive_compact` + `is_prompt_too_long` → 注入为 `llm_call_wrapper`（包住 client.create，处理 429/529 重试、prompt_too_long 反应式压缩、max_tokens 升级、fallback 模型） | s11 |
| **Cron s14** | `ottercode/persistence/cron.py` | `CronJob` 数据类 + `cron_scheduler_loop` 守护线程写 `cron_queue` + 3 个工具（schedule/list/cancel）；pre_turn 调 `consume_cron_queue()` 把触发任务注入为 user 消息 | s14 |
| **MCP s19** | `ottercode/mcp.py` | `MCPClient` + `assemble_tool_pool` 把外部 MCP 工具转成 `mcp__{server}__{tool}` 前缀的 ToolSpec 注册进 Registry；`connect_mcp` 工具触发重新装配 | s19 |
| **s20 合体** | `ottercode/cli/app.py` 扩展 | `build_agent` 按全部 Config flag 把上述机制都挂到一个循环；回归测试验证全机制共存 | s20 |

**Config 新增 flag**（`core/config.py`），默认全 False（向后兼容 Phase 1/2 行为）：
```python
enable_permissions: bool = False
enable_hooks: bool = False
enable_memory: bool = False
enable_system_prompt: bool = False
enable_error_recovery: bool = False
enable_cron: bool = False
enable_mcp: bool = False
```
`load_config` 读取 `OTTER_ENABLE_PERMISSIONS` 等 env（"1"/"true" → True）。`build_agent` 按 flag 注入。

**挂载优先级**（`build_agent` 里组装顺序）：
1. system prompt 用 `assemble_system_prompt`（若 enable_system_prompt）否则沿用 Phase 1/2 硬编码
2. `llm_call_wrapper` = error recovery（若 enable_error_recovery）
3. `pre_tool_use` = hooks.trigger("PreToolUse")（内含权限 hook，若 enable_permissions/hooks）
4. `post_tool_use` = hooks.trigger("PostToolUse")
5. pre_turns 追加：memory.load_memories、cron.consume_cron_queue（在现有 todo/compact 之前）
6. post_turns 追加：memory.extract+consolidate
7. 注册工具：cron 3 个、mcp 工具池

---

## 3. 落地任务划分

Phase 3 拆成 10 个任务，TDD 驱动，每个独立可测。顺序按依赖：先改循环（加挂载点），再各机制，最后合体。

| # | 任务 | 内容 | 依赖 |
|---|---|---|---|
| 0 | 循环扩展点 | `AgentLoop` 加 `pre_tool_use`/`post_tool_use`/`llm_call_wrapper` 可选钩子，循环 `run()` 在对应位置调用；默认 None 零回归 + 测试 | — |
| 1 | Config 扩展 | 加 7 个 `enable_*` flag（默认 False）+ `load_config` 读取 `OTTER_ENABLE_*` env | 0 |
| 2 | 权限 s03 | `permissions.py`：`PermissionChecker`（deny list + 规则 + 工作区逃逸检查），作为 PreToolUse hook 的实现 | 0 |
| 3 | Hooks s04 | `hooks.py`：`HookBus`（4 事件）+ `register_hook`/`trigger_hooks`；权限注册为 PreToolUse hook；`build_agent` 注入 pre/post_tool_use | 0,2 |
| 4 | System Prompt s10 | `context/prompt.py`：`assemble_system_prompt(context)` 段拼接 + 缓存；`build_agent` 用它替换硬编码 system | 1 |
| 5 | Memory s09 | `context/memory.py`：select/extract/consolidate 三子系统写 `.memory/`；pre_turn 注入相关记忆，post_turn 提取+合并；依赖 system prompt 注入索引 | 4 |
| 6 | Error Recovery s11 | `errors.py`：`RecoveryState`+`with_retry`+`reactive_compact`+`is_prompt_too_long`；注入为 `llm_call_wrapper` | 0 |
| 7 | Cron s14 | `persistence/cron.py`：`CronJob`+守护线程+`cron_queue`+3 工具；pre_turn 注入触发任务 | 1 |
| 8 | MCP s19 | `mcp.py`：`MCPClient`+`assemble_tool_pool`+`connect_mcp` 工具；mock MCP server 供测试 | 0 |
| 9 | s20 合体 + README | `build_agent` 按全 flag 装配；集成测试验证全机制共存；README 加 Phase 3 章节 | 全部 |

### 关键测试策略

- **Task 0**：用 `ScriptedClient` 验证 `pre_tool_use` 返回拒绝原因时 dispatch 被跳过、`llm_call_wrapper` 包住 create、`post_tool_use` 收到 result；且三个钩子全 None 时行为与 Phase 1/2 一致（跑现有 69 测试零回归）。
- **Task 6（Error Recovery）**：mock 一个 `client.create` 先抛 `prompt_too_long` 再成功的 `RecoveryClient`，验证 `llm_call_wrapper` 反应式压缩后重试成功。
- **Task 9**：一个端到端测试，开启多个 flag，验证权限拦截 + memory 注入 + cron 触发共存。

### s20 合体的范围

不重写 `build_agent`，而是在现有 `build_agent` 上**追加** Phase 3 机制的注入分支（按 flag）。Phase 1/2 的注入逻辑保持不变。回归用 Phase 1/2 的 e2e 测试 + 新的全机制测试。

---

## 4. 技术栈与约束

- Python 3.10+；复用 Phase 1/2 的 venv 与依赖。
- 循环控制流不改，只加 3 个可选钩子挂载点。
- 新 Config flag 默认全 False（零回归）。
- 所有新机制模块独立可测（mock LLM，无真实 API 调用）。
- MCP 用 mock server 测试（不引入真实 MCP 运行时/OAuth）。
- 每个任务 TDD + 提交。
