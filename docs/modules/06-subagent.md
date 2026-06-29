# 06 · Subagent —— 上下文隔离的子代理

> 一句话定位：大任务拆小，子 agent 用全新 messages[] 干活，只把最终结论带回来。

## 一、整体架构定位

主 agent 在做复杂任务时，常会被「探索过程的噪声」淹没上下文：搜了一堆文件、读了几大段代码、试错若干次，这些中间观察全堆在主 agent 的 `messages[]` 里，挤占有限的有效上下文窗口，导致后续推理质量下降。

Subagent 机制（机制编号 s06）就是用来解决这个问题的。它的核心思路是 **「派一个干净的人去干脏活，干完只把结论交回来」**：

- 主 agent 通过调用 `task` 工具派发一个子任务；
- 子 agent 跑在一个**全新的 `AgentLoop`** 上，用**全新的 `messages[]`**（只含任务描述一条）从零开始干活；
- 子 agent 独立完成搜索、读写、试错，全部中间过程留在自己的 `messages[]` 里，**不回传给主 agent**；
- 最终只把**最后一条 assistant 文本**作为工具结果返回给主 agent。

所以主 agent 的上下文只增加了一条「子任务结论」文本，而不是几十条搜索/读取记录。这是「上下文隔离」的精髓：**把噪声留在子进程，把信号还给父进程**。

挂载点：注册工具（`task` 工具）。模块：`ottercode/planning/subagent.py`，在 `cli/app.py::build_agent` 里按 `config.enable_planning` 注入。

---

## 二、核心数据结构

### 1. `SUB_SYSTEM` —— 子 agent 专属系统提示

```python
# ottercode/planning/subagent.py:5-6
SUB_SYSTEM = ("You are a coding agent. Complete the task you were given, "
              "then return a concise summary. Do not delegate further.")
```

子 agent 不复用主 agent 那套组装好的系统提示（含工作目录、技能目录、todo 提醒等），而是用这条**极简、聚焦**的提示。最后一句 `Do not delegate further.` 是递归防护的提示层兜底（见第四节）。

### 2. `spawn_subagent` —— 子代理执行入口

```python
# ottercode/planning/subagent.py:19-20
def spawn_subagent(description: str, client, registry_factory,
                   system: str = SUB_SYSTEM, max_turns: int = 30) -> str:
```

签名要点：
- `description`：子任务描述（会作为子 agent 的唯一 user 消息）。
- `client`：复用主 agent 的 LLM 客户端（共享后端/模型，但不共享会话状态）。
- `registry_factory`：一个**工厂函数**（无参 callable），每次 spawn 时调用以产出子 agent 的工具注册表。用工厂而非固定 registry，是为了保证每次 spawn 都是全新、隔离的实例。
- `system`：默认 `SUB_SYSTEM`，可覆盖。
- `max_turns=30`：子 agent 最多跑 30 轮（主 agent 默认 50，见 `core/loop.py:22`），防失控。
- 返回值是 `str`：只返回最终文本，不返回 messages 历史。

### 3. `_extract_text` —— 从 content 里抽取纯文本

```python
# ottercode/planning/subagent.py:9-16
def _extract_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(t for t in texts if t)
    return ""
```

LLM 的 `content` 可能是纯字符串，也可能是 content blocks 列表（`text` / `tool_use` / `tool_result` 等类型混合）。该函数只挑出 `type == "text"` 的块、拼成一段字符串，其余类型（尤其 `tool_result`、`tool_use`）一律丢弃。这是「只取最终文本」语义的底层支撑。

---

## 三、核心代码讲解

### 1. `spawn_subagent` 的执行流

```python
# ottercode/planning/subagent.py:22-33
    registry = registry_factory()                                    # ① 全新工具注册表
    loop = AgentLoop(client, registry, system, max_turns=max_turns)  # ② 全新循环(无任何 hook)
    messages = [{"role": "user", "content": description}]            # ③ 全新消息列表
    loop.run(messages)                                               # ④ 跑完,原地改写 messages
    text = _extract_text(messages[-1].get("content")) if messages else ""  # ⑤ 取最后一条
    if not text:                                                     # ⑥ fallback:反向扫
        for msg in reversed(messages):
            if msg.get("role") == "assistant":
                text = _extract_text(msg.get("content"))
                if text:
                    break
    return text or "Subagent stopped without a final answer."        # ⑦ 兜底默认串
```

逐步拆解：

- **① `registry = registry_factory()`**（`subagent.py:22`）：调用工厂拿到子 agent 的工具表。在 `cli/app.py` 里这个工厂是 `lambda: _subagent_registry()`，返回的注册表**只含 builtins、不含 `task`**（见第四节）。
- **② `loop = AgentLoop(client, registry, system, max_turns=max_turns)`**（`subagent.py:23`）：构造一个新循环。注意这里只传了 `client / registry / system / max_turns` 四个参数，`AgentLoop.__init__` 的 `pre_turn / post_turn / pre_tool_use / post_tool_use / llm_call_wrapper` 全部取默认值 `None`（见 `core/loop.py:16-22`）。也就是说**子 agent 不挂任何机制 hook**：没有 TodoWrite 催更、没有 Compact 压缩、没有 Memory 注入、没有权限检查、没有 Error Recovery。它是一个「裸」循环。
- **③ `messages = [{"role": "user", "content": description}]`**（`subagent.py:24`）：全新消息列表，唯一一条就是任务描述。父 agent 的历史**完全不进来**——这是上下文隔离的根。
- **④ `loop.run(messages)`**（`subagent.py:25`）：`AgentLoop.run` 会原地 `append` assistant 轮和 tool_result 轮（见 `core/loop.py:54, 87`），直到模型不再要求工具调用或跑满 `max_turns`。返回的 `messages` 已被改写。
- **⑤ 取最后一条**（`subagent.py:26`）：`_extract_text(messages[-1].get("content"))`。正常情况下循环以「模型不再 tool_use」收尾，最后一条是 assistant 文本（`core/loop.py:62-63`），这一步就能拿到结论。
- **⑥ fallback 反向扫描**（`subagent.py:27-32`）：当最后一条不是 assistant 文本时（典型场景：`max_turns` 在一次工具调用中途耗尽，最后一条是 `{"role":"user","content":[tool_results]}`，见 `core/loop.py:87-88`），`_extract_text` 在 tool_result 块上返回空串，于是触发反向遍历，找到**最后一条 role==assistant** 且有文本的消息。这保证即使非正常收尾也能尽量榨出一段结论。
- **⑦ 兜底**（`subagent.py:33`）：实在没有文本，返回固定串 `"Subagent stopped without a final answer."`，保证调用方永远拿到非空字符串。

### 2. `subagent_spec` —— 把 spawn 包装成 `task` 工具

```python
# ottercode/planning/subagent.py:36-45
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

- 工具名 `task`，schema 只有一个必填字段 `description`（`subagent.py:40-42`）。
- handler 是个闭包 `lambda description: ToolResult(spawn_subagent(...))`（`subagent.py:43-44`）：把 `client`、`registry_factory`、`system` 在注册时**固化**进闭包，模型调用时只传 `description`。
- 返回 `ToolResult(text)`（`ToolResult` 定义见 `core/tools.py:7-10`，只有 `content: str` 和 `is_error: bool`）。所以主 agent 在自己的 `messages[]` 里看到的是一条普通 `tool_result`，内容是子 agent 的最终文本——没有历史、没有中间过程。

### 3. 在 `cli/app.py` 里的接线

```python
# ottercode/cli/app.py:27-36  (节选自 build_agent)
    if config.enable_planning:
        from ottercode.planning.subagent import subagent_spec, SUB_SYSTEM
        ...
        # subagent gets a fresh registry of only builtins (no task tool)
        registry.register(subagent_spec(client, lambda: _subagent_registry(), SUB_SYSTEM))
```

- 只有 `config.enable_planning` 开启时才注册 `task` 工具（`app.py:27`）。未开规划的主 agent 根本没有派子 agent 的能力。
- `registry_factory` 实参是 `lambda: _subagent_registry()`（`app.py:36`）——一个 thunk，每次 spawn 时才求值，保证隔离。

---

## 四、上下文隔离与递归防护

### 1. 上下文隔离：三层「全新」

子 agent 与主 agent 的隔离不是只靠「fresh messages」一层，而是三层叠加：

| 层次 | 主 agent | 子 agent | 出处 |
|---|---|---|---|
| 消息列表 | 累积的完整历史 | `[{user, description}]` 全新 | `subagent.py:24` |
| 工具注册表 | 全套机制工具 | **仅 5 个 builtins** | `app.py:130-134` |
| 循环 hook | pre_turn/post_turn/pre_tool_use/post_tool_use/llm_call_wrapper 按配置挂载 | **全部 None** | `subagent.py:23` + `loop.py:16-22` |
| 系统提示 | 组装后的复合提示 | 独立 `SUB_SYSTEM` | `subagent.py:5-6` |

第三层尤其容易被忽略：因为 `spawn_subagent` 构造 `AgentLoop` 时没传任何 hook，子 agent 跑的是「裸循环」——**没有 Memory 注入/提取、没有 Compact、没有 TodoWrite 催更、没有 Permission 检查、没有 Error Recovery**。这意味着子 agent 的工具调用不经过权限校验、LLM 调用不经过重试包装。这是一个有意的设计权衡（隔离优先），也是一个面试考点（见第六节）。

### 2. 递归防护：builtins-only 注册表

如果子 agent 还能再调 `task`，就会无限递归 spawn，最终耗尽资源。OtterCode 用「工具不注册」从根上杜绝：

```python
# ottercode/cli/app.py:130-134
def _subagent_registry():
    reg = Registry()
    for spec in builtin_specs():
        reg.register(spec)
    return reg
```

`_subagent_registry` 只注册 `builtin_specs()`——即 `bash / read_file / write_file / edit_file / glob` 这 5 个（见 `core/builtin.py:72-111`），**不注册 `task`、`todo_write`、`load_skill` 或任何其它机制工具**。所以子 agent 在它的工具列表里根本看不到 `task`，模型无法选择一个不存在的工具。

三重兜底，确保「子 agent 不能再派子 agent」：

1. **工具层**：子 agent 的 registry 不含 `task`（`app.py:131-133`）。即使模型幻觉出 `task` 调用，`Registry.dispatch` 对未知工具会返回 `ToolResult(f"Unknown tool: {name}", is_error=True)`（`core/tools.py:35-36`），调用直接报错，不会触发任何 spawn 逻辑。
2. **提示层**：`SUB_SYSTEM` 末尾 `Do not delegate further.`（`subagent.py:6`），从语义上告诫模型不要再委派。
3. **结构层**：`registry_factory` 每次返回全新 `Registry()`（`app.py:131`），不存在子 agent 复用父 registry、意外继承 `task` 工具的可能。

注意：`_subagent_registry` 返回的注册表同样不含 `todo_write` / `load_skill`，所以子 agent 既不能写 todo，也不能加载技能——它是一个「只用基础工具干活」的精简执行体。

---

## 五、关键设计决策

1. **`max_turns=30`（主 agent 默认 50）**（`subagent.py:20` vs `loop.py:22`）：子 agent 是被派去干一件**明确的子任务**的，不该无限探索。更小的 turn 上限是「防失控」的硬约束——即便子 agent 陷入循环，最多烧 30 轮就强制结束。

2. **只返回最终文本，不返回历史**（`subagent.py:26, 33`）：`spawn_subagent` 的返回类型是 `str`，handler 再包成 `ToolResult(text)`（`subagent.py:43-44`）。父 agent 的 `messages[]` 只增加一条 tool_result 文本，子 agent 的几十轮搜索/试错全部丢弃。这正是「上下文不污染父」的实现方式——用信息瓶颈换父上下文的洁净。

3. **fallback 反向扫描**（`subagent.py:27-32`）：为什么需要？因为循环不一定以 assistant 文本收尾。当 `max_turns` 在一次工具调用中途耗尽时，`AgentLoop.run` 的最后一行 `messages.append({"role":"user","content":results})`（`loop.py:87`）后 for 循环结束、return（`loop.py:88`），此时 `messages[-1]` 是 user 角色的 tool_result 块，`_extract_text` 对它返回 `""`。fallback 于是反向找最后一条 assistant 消息，尽量榨出结论；都没有则用兜底串（`subagent.py:33`）。这让「非正常收尾」也有可读输出。

4. **独立的 `SUB_SYSTEM`**（`subagent.py:5-6`）：子 agent 不继承父的系统提示，避免把父的技能目录、todo 提醒等无关上下文带进来，保持子任务聚焦。

5. **工厂模式注入 registry**（`subagent.py:19, 22` + `app.py:36`）：用 `registry_factory`（callable）而非现成 registry 实例，保证每次 spawn 都拿到全新、隔离的注册表，且把「子 agent 能用什么工具」的策略权留给接线层（`cli/app.py`），`subagent.py` 本身不写死工具集——解耦执行逻辑与策略配置。

6. **共享 `client` 但不共享会话**（`app.py:36` 传入 `client`）：子 agent 复用同一个 LLM 客户端实例（省去重复建连），但 `messages[]` 全新，所以是「同后端、不同会话」。

---

## 六、面试可能问到的问题

**Q1：为什么需要子 agent？不能让主 agent 自己干完吗？**
核心是**上下文卫生**。主 agent 在长任务里会累积大量中间观察（文件内容、搜索结果、试错记录），这些噪声挤占有效上下文窗口，导致后续推理质量下滑甚至「遗忘」早期目标。子 agent 把噪声留在自己独立的 `messages[]` 里，只回传一条结论文本（`subagent.py:33` 返回 `str`），主 agent 上下文几乎不被污染。本质是用「信息瓶颈」保护父上下文。

**Q2：上下文隔离具体是怎么实现的？**
三层「全新」叠加，而不只是 fresh messages：
1. `messages = [{"role":"user","content":description}]`（`subagent.py:24`）——父历史不进入；
2. `AgentLoop(client, registry, system, max_turns=...)`（`subagent.py:23`）构造时**不传任何 hook**，`pre_turn/post_turn/pre_tool_use/post_tool_use/llm_call_wrapper` 全为 `None`（`loop.py:16-22`），所以子 agent 跑裸循环，没有 Memory 注入、没有 Compact、没有权限检查；
3. 用独立 `SUB_SYSTEM`（`subagent.py:5-6`）而非父的复合系统提示。

**Q3：如何防止子 agent 无限递归地再 spawn 子 agent？**
三重兜底：
- 工具层：子 agent 的 registry 由 `_subagent_registry()` 产出，只注册 5 个 builtins、**不含 `task`**（`app.py:130-134` + `builtin.py:72-111`），模型选不到该工具；
- 即使模型幻觉调用，`Registry.dispatch` 对未知工具返回 `is_error=True` 的错误结果（`tools.py:35-36`），不会触发 spawn；
- 提示层 `SUB_SYSTEM` 写明 `Do not delegate further.`（`subagent.py:6`）。结构上 `registry_factory` 每次返回全新 `Registry()`（`app.py:131`），杜绝复用父 registry。

**Q4：为什么只返回最终文本，不把子 agent 的完整历史带回？**
返回类型刻意定为 `str`（`subagent.py:20, 33`），再包成 `ToolResult(text)`（`subagent.py:43-44`）。若回传历史，等于把子 agent 的噪声原样灌进父上下文，隔离就失去意义。只回传结论，让父 agent 用一条 tool_result 的代价换取「子任务已解决」的信号——这是用信息瓶颈换上下文洁净。

**Q5：子 agent 能调用哪些工具？**
只能用 `builtin_specs()` 提供的 5 个基础工具：`bash / read_file / write_file / edit_file / glob`（`builtin.py:75-110`）。它**没有** `task`（不能派子）、`todo_write`（不能写计划）、`load_skill`（不能用技能），也没有持久化、MCP、cron 等机制工具。它是一个「只用基础工具干一件明确子任务」的精简执行体。

**Q6：子 agent 和主 agent 共享状态吗？**
部分共享、部分隔离，要分清：
- **隔离**：`messages[]`（会话上下文）、Memory、Todo、Skills、系统提示——子 agent 全部不带；
- **共享**：LLM `client`（同后端同模型，`app.py:36` 传入）、**文件系统/工作目录**（builtins 通过全局 `workdir()` 操作同一片磁盘，`builtin.py:11,60`）。
所以子 agent 写的文件主 agent 能看到——隔离的是「对话上下文」，不是「工作区」。这意味着子 agent 的副作用对父可见，设计子任务时需注意文件协作。

**Q7：子 agent 跑到 `max_turns=30` 还没结束怎么办？会抛异常吗？**
不抛异常。`AgentLoop.run` 的 for 循环跑满 30 次后正常 `return messages`（`loop.py:34, 88`）。此时 `messages[-1]` 很可能是 user 角色的 tool_result 块，`_extract_text` 返回 `""`，触发 `spawn_subagent` 的 fallback 反向扫描（`subagent.py:27-32`）找最后一条 assistant 文本；若仍无文本，返回兜底串 `"Subagent stopped without a final answer."`（`subagent.py:33`）。主 agent 收到的是一段「未完成」的文本结果，可据此决定是否重派或换策略。注意：子 agent 没挂 Error Recovery 的 `llm_call_wrapper`，所以也不会触发重试/压缩，超限即停。

**Q8：子 agent 失败（报错/超时/无结论）如何影响主流程？**
主流程**不会崩溃**。子 agent 的所有输出都收敛成一条 `ToolResult` 文本塞回主 agent 的 `messages[]`（`subagent.py:43-44`）。无论子 agent 是工具报错、跑满 max_turns、还是没有 assistant 文本（走兜底串），主 agent 看到的都是一条 tool_result——要么是结论，要么是错误描述/兜底串。主 agent 据此继续推理。值得注意的权衡：因为子 agent 跑裸循环（无 `pre_tool_use` 权限检查、无 `llm_call_wrapper` 错误恢复），它的工具调用**不经过权限校验**，失败也不会自动重试——隔离的代价是子 agent 缺少这些安全/韧性机制，设计时应让子任务范围明确、副作用可控。
