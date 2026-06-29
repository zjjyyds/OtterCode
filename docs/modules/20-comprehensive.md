# 20 · Comprehensive —— 机制很多，循环一个

> 一句话定位：前面所有机制回到一个完整 harness。build_agent 按 Config flag 把全部机制挂到一个循环。

## 一、整体架构定位

s20 是合体章：不是新机制，是把 s01-s19 全部机制归到同一个 `AgentLoop`。`build_agent` 是装配中心，按 `Config` flag 决定挂哪些。Phase 1/2/3 三阶段都复用这一个函数。循环本体始终不变。

- **核心不变量**：`AgentLoop.run` 的控制流（`core/loop.py:33-88`）从不随机制增减而改变。机制只能通过 6 个挂载点接入，不能改 loop 本身。
- **装配中心**：`build_agent(config)`（`cli/app.py:10`）是唯一入口，接收一个 `Config`，返回 `(loop, state)`。三阶段（planning / persistence / team / compact → permissions / hooks / memory / system_prompt / error_recovery / cron / mcp）都通过 flag 在此函数内叠加。
- **设计意图**：让"加机制" = "加一个 flag 分支"，而不是 fork loop。新机制对既有代码零侵入。

## 二、核心数据结构

### Config（`core/config.py:12-27`）

全部 `enable_*` flag：

Phase 1/2 机制（默认 True，已稳定）：
- `enable_planning: bool = True`（`config.py:16`）
- `enable_persistence: bool = True`（`config.py:17`）
- `enable_team: bool = True`（`config.py:18`）
- `enable_compact: bool = True`（`config.py:19`）

Phase 3 机制（默认 False，零回归）：
- `enable_permissions: bool = False`（`config.py:21`）
- `enable_hooks: bool = False`（`config.py:22`）
- `enable_memory: bool = False`（`config.py:23`）
- `enable_system_prompt: bool = False`（`config.py:24`）
- `enable_error_recovery: bool = False`（`config.py:25`）
- `enable_cron: bool = False`（`config.py:26`）
- `enable_mcp: bool = False`（`config.py:27`）

环境变量加载：`load_config`（`config.py:30-42`）读 `OTTER_ENABLE_*`，经 `_bool`（`config.py:8-9`）解析 truthy 集合 `{"1","true","yes","on"}`。

### build_agent 返回值（`cli/app.py:10-127`）

返回 `(loop, state)`：
- `loop`：装配好的 `AgentLoop`（`app.py:123-126`）。
- `state: dict`（`app.py:17`）：收集各机制运行时状态，供测试访问。键按启用 flag 而定，包括 `todo` / `skills` / `background` / `recovery` / `cron` / `mcp`。

### AgentLoop 的 6 个挂载点（`core/loop.py:16-31`）

构造签名除 `client` / `registry` / `system` / `max_turns` 外，暴露 6 个挂载点：
1. `pre_turn`（`loop.py:26`）——每次 LLM 调用前
2. `post_turn`（`loop.py:27`）——每个 assistant turn 后
3. `pre_tool_use`（`loop.py:28`）——每次工具分发前，可拒绝
4. `post_tool_use`（`loop.py:29`）——每次工具分发后
5. `llm_call_wrapper`（`loop.py:30`）——包裹 LLM 调用
6. 工具注册（`registry`，`loop.py:23`）——通过 `Registry.register` 挂工具

## 三、核心代码讲解

### 0. 公共基础（`app.py:15-25`）

```python
client = llm_registry.make_client(config)          # app.py:15 —— 经模块对象取，便于 monkeypatch
registry = Registry()                              # app.py:16
state: dict = {}                                   # app.py:17
for spec in builtin_specs():                       # app.py:20-21 —— builtins 永远注册
    registry.register(spec)
system_parts = [f"You are a coding agent at {workdir()}. ..."]  # app.py:23
pre_turns = []                                     # app.py:24
post_turns = []                                    # app.py:25
```

要点：
- builtins 无条件注册（`app.py:19-21`），是所有机制的最小公共底座，subagent 也只复用 builtins。
- `make_client` 故意通过 `llm_registry` 模块对象访问（`app.py:15` 注释），而非 `from ... import make_client`，否则测试 monkeypatch 不生效。
- `system_parts` 是 system prompt 累加器，各机制往里追加片段；`pre_turns` / `post_turns` 是钩子列表，最后折叠成单一闭包。

### 1. enable_planning（`app.py:27-43`）

```python
from ...planning.todo import TodoState, todo_spec, make_pre_turn as todo_pre
from ...planning.subagent import subagent_spec, SUB_SYSTEM
from ...planning.skills import SkillRegistry, load_skill_spec, skills_dir_default
todo_state = TodoState(); state["todo"] = todo_state
registry.register(todo_spec(todo_state))           # todo 工具
pre_turns.append(todo_pre(todo_state))             # nag pre_turn：每轮提醒未完成 todo
registry.register(subagent_spec(client, lambda: _subagent_registry(), SUB_SYSTEM))  # app.py:36
skill_reg = SkillRegistry(); skill_reg.scan(skills_dir_default())
state["skills"] = skill_reg
registry.register(load_skill_spec(skill_reg))      # load_skill 工具
system_parts.append("Skills available:\n" + skill_reg.list_catalog() + ...)  # app.py:41-42
system_parts.append("Before multi-step tasks, use todo_write to plan.")        # app.py:43
```

三件事：todo（工具 + nag pre_turn）、subagent（工具，builtins-only registry 防递归）、skills（工具 + catalog 注入 system）。

### 2. enable_compact（`app.py:45-47`）

```python
from ...context.compact import make_pre_turn as compact_pre
pre_turns.append(compact_pre(client, enabled=True))
```

上下文压缩挂为 pre_turn（append 在 todo 之后）。

### 3. enable_persistence（`app.py:49-56`）

```python
from ...persistence.tasks import task_specs
from ...persistence.background import BackgroundRunner
for spec in task_specs(): registry.register(spec)   # create_task / list_tasks / get_task 等
bg = BackgroundRunner(); state["background"] = bg
post_turns.append(_make_bg_post_turn(bg))           # 每 turn 后收集后台通知，塞回消息
```

task 工具 + background post_turn。`_make_bg_post_turn`（`app.py:137-143`）把 `bg.collect()` 的通知以 text block 追加到最后一条消息的 content。

### 4. enable_team（`app.py:58-61`）

```python
from ...team.worktree import worktree_specs
for spec in worktree_specs(): registry.register(spec)
```

只挂 worktree 工具，无钩子。

### 5. Phase 3：hooks + permissions（`app.py:63-76`）

```python
hook_bus = None; pre_tool_use = None; post_tool_use = None; llm_call_wrapper = None  # app.py:64-67
if config.enable_hooks or config.enable_permissions:
    from ...hooks import HookBus
    hook_bus = HookBus()
    if config.enable_permissions:
        from ...permissions import PermissionChecker
        hook_bus.register("PreToolUse", PermissionChecker().as_pre_tool_use())   # app.py:74
    pre_tool_use = hook_bus.as_pre_tool_use()      # app.py:75
    post_tool_use = hook_bus.as_post_tool_use()    # app.py:76
```

hooks 和 permissions 共享同一个 `HookBus`：permissions 是挂在 `PreToolUse` 上的一个 hook。二者任一开都建 bus。

### 6. Phase 3：error_recovery（`app.py:78-81`）

```python
from ...errors import RecoveryState, make_llm_call_wrapper
state["recovery"] = RecoveryState()
llm_call_wrapper = make_llm_call_wrapper(state["recovery"])
```

挂到 `llm_call_wrapper`（`loop.py:44-51` 中包裹 LLM 调用的挂载点）。

### 7. Phase 3：memory（`app.py:83-86`）

```python
from ...context import memory as memory_mod
pre_turns.insert(0, memory_mod.make_pre_turn(client))   # insert(0)：靠前
post_turns.append(memory_mod.make_post_turn(client))
```

注意 `insert(0)`：memory pre_turn 排在 todo / compact 之前。

### 8. Phase 3：cron（`app.py:88-95`）

```python
from ...persistence.cron import CronScheduler, cron_specs
sched = CronScheduler(); state["cron"] = sched
for spec in cron_specs(sched): registry.register(spec)   # schedule_cron / list_crons / cancel_cron
pre_turns.insert(0, sched.make_pre_turn())               # insert(0)：最靠前
sched.start()                                             # 启动 daemon 线程
```

cron 工具 + pre_turn（注入 `[Scheduled] {prompt}` user 消息，见 `cron.py` `make_pre_turn`）+ `start()` 起后台 daemon 线程（`cron.py:85-93`）。

### 9. Phase 3：mcp（`app.py:97-101`）

```python
from ...mcp import MCPRegistry, mcp_connect_spec
mcp_reg = MCPRegistry(); state["mcp"] = mcp_reg
registry.register(mcp_connect_spec(mcp_reg, registry))   # connect_mcp 工具
```

### 10. enable_system_prompt 的 if/else 折叠（`app.py:103-113`）

```python
if config.enable_system_prompt:
    from ...context.prompt import get_system_prompt, update_context
    ctx = update_context({"enabled_tools": [s["name"] for s in registry.specs()],
                          "workspace": str(workdir()), "memories": ""}, [])
    ctx["extra"] = "\n\n".join(system_parts)     # app.py:110 —— 关键修复
    system = get_system_prompt(ctx)
else:
    system = "\n\n".join(system_parts)           # app.py:113 —— 原始拼接
```

if 分支用 prompt 组装器，但把累计的 `system_parts`（workdir 提示、skills catalog、"use todo_write to plan"）折叠进 `ctx["extra"]`，否则会丢失 planning / skills 上下文（见注释 `app.py:107-109`）。

### 11. 折叠钩子列表 + 组装 AgentLoop（`app.py:115-127`）

```python
def pre_turn(messages):                           # app.py:115-117
    for fn in pre_turns: fn(messages)
def post_turn(response, messages):                # app.py:119-121
    for fn in post_turns: fn(response, messages)
loop = AgentLoop(client, registry, system,
                 pre_turn=pre_turn, post_turn=post_turn,
                 pre_tool_use=pre_tool_use, post_tool_use=post_tool_use,
                 llm_call_wrapper=llm_call_wrapper)   # app.py:123-126
return loop, state                                      # app.py:127
```

多个机制的同名钩子被折叠成单一闭包，按列表顺序执行。

## 四、装配顺序与 flag 门控

### flag 默认值

- Phase 1/2 flag（planning / persistence / team / compact）默认 **True**（`config.py:16-19`）——已稳定机制。
- Phase 3 flag（permissions / hooks / memory / system_prompt / error_recovery / cron / mcp）默认 **False**（`config.py:21-27`）——零回归：不开则行为与 Phase 1/2 完全一致。

> 注：并非"全默认 False"。Phase 1/2 是已交付机制默认开；零回归保证针对的是 Phase 3 新增机制——它们默认关，且关掉时行为与上一阶段完全一致。

### pre_turns 顺序（关键）

按代码执行顺序累加（append 尾部、`insert(0)` 头部）：
1. planning：`append(todo_pre)` → `[todo]`
2. compact：`append(compact_pre)` → `[todo, compact]`
3. memory：`insert(0, memory_pre)` → `[memory, todo, compact]`
4. cron：`insert(0, cron_pre)` → `[cron, memory, todo, compact]`

最终 pre_turn 闭包执行顺序：**cron → memory → todo → compact**（`app.py:116`）。cron / memory 用 `insert(0)` 抢到最前，确保注入的上下文 / 调度提示在 todo nag 和 compact 压缩之前进入 messages——否则 compact 可能先裁掉刚注入的内容。

### system_prompt 的 if/else 折叠（防丢 planning 上下文）

开 system_prompt 时若不折叠 `system_parts` 进 `extra`，会丢掉 planning 累加的 skills catalog 和 "use todo_write to plan"——这是审查发现的 bug，修复见 `app.py:110`（`ctx["extra"] = "\n\n".join(system_parts)`）+ 注释 `app.py:107-109`。

### lazy import

每个机制的 `from ... import` 都在对应 `if config.enable_*:` 分支内（`app.py:28 / 46 / 50 / 59 / 70 / 73 / 79 / 84 / 89 / 98 / 104`）。禁用机制不会加载其模块——既省启动开销，也保证零回归（连代码都不进内存）。

### 钩子 None 时零回归

`loop.py` 对每个钩子都 `if self.xxx:` 判空（`loop.py:35 / 44 / 56 / 68 / 78`），None 即 no-op。未启用机制的钩子保持 `None`（`app.py:64-67` 初值）。

## 五、关键设计决策

1. **flag 门控（按需启用）**：每个机制一个独立 flag，互不强求。Phase 3 默认 False 保证不破坏 Phase 1/2。
2. **additive 装配（Phase 1/2 不变）**：Phase 3 机制全部以新增 `if` 分支叠加，不动既有分支。同一 `build_agent` 服务三阶段。
3. **lazy import**：import 在 flag 分支内，禁用即不加载，省内存 + 隔离故障域。
4. **state dict 收集各机制状态**：`state["todo"]` / `["skills"]` / `["background"]` / `["recovery"]` / `["cron"]` / `["mcp"]`（`app.py:32 / 39 / 55 / 80 / 91 / 100`），测试可直接访问内部状态断言，不必窥探 loop。
5. **subagent 递归防护**：`subagent_spec` 传入 `lambda: _subagent_registry()`（`app.py:36`），`_subagent_registry()` 只注册 builtins（`app.py:130-134`）。子 agent 没有 task / subagent / skills / worktree 等工具，是叶子 agent，无法再 spawn。
6. **钩子 None 时零回归**：`loop.py` 判空调用，未启用机制的钩子为 None 不执行。
7. **同名钩子折叠成单一闭包**：避免 loop 持有钩子列表，loop 接口保持"单钩子"简洁（`loop.py:16-22`），多机制靠 `app.py:115-121` 折叠。
8. **6 挂载点正交**：pre_turn / post_turn / pre_tool_use / post_tool_use / llm_call_wrapper / registry 覆盖了"轮前 / 轮后 / 工具前 / 工具后 / LLM 调用包裹 / 工具注册"全部扩展面，机制各取所需，互不冲突。

## 六、面试可能问到的问题

**Q1：为什么用 flag 门控，而非总是全开？**
A：三个理由。(1) 零回归：Phase 3 默认 False（`config.py:21-27`），不开则行为等同 Phase 1/2，便于灰度。(2) 可测试：测试可只开一个 flag 隔离机制（`state` dict 还暴露内部状态，`app.py:17`）。(3) lazy import（`app.py` 各分支内 import）：禁用的机制连模块都不加载，省启动开销、隔离故障域。代价是 flag 组合空间大，但正交挂载点让组合天然安全。

**Q2：build_agent 的装配顺序重要吗？**
A：工具注册顺序不影响（`Registry` 按名字 dispatch，`loop.py:77`）。但 **pre_turn 顺序重要**：cron、memory 用 `insert(0)`（`app.py:85 / 94`）抢到列表最前，最终执行序 cron → memory → todo → compact（`app.py:116`）。原因：cron 注入的 `[Scheduled]` 提示和 memory 注入的回忆应在 todo nag 和 compact 压缩之前进入 messages——否则 compact 可能先裁掉刚注入的内容。post_turn 顺序（`app.py:120`）相对不敏感。

**Q3：如何保证零回归？**
A：四道防线。(1) Phase 3 flag 默认 False（`config.py:21-27`）。(2) lazy import：禁用机制的模块不加载。(3) 钩子初值为 None（`app.py:64-67`），`loop.py` 判空调用（`loop.py:35 / 44 / 56 / 68 / 78`），None 即 no-op。(4) system_prompt 的 if/else（`app.py:103-113`）：不开时走 `else` 的纯 `"\n\n".join(system_parts)`，与引入 system_prompt 前完全一致。

**Q4：subagent 如何防递归？**
A：靠 registry 隔离。`subagent_spec` 接收 `registry_factory=lambda: _subagent_registry()`（`app.py:36`），而 `_subagent_registry()` 只注册 builtins（`app.py:130-134`）。子 agent 的 loop（`subagent.py:23`）拿到的是只含 builtins 的 registry，没有 `task` / `subagent` / `skills` / `worktree` 工具，是叶子节点，物理上无法再 spawn 子 agent。注：subagent 工具本身名为 "task"（`subagent.py:38`），与 persistence 的 `create_task` / `list_tasks` / `get_task` 不冲突。

**Q5：system_prompt 和 planning 同时开为什么有 bug？怎么修的？**
A：bug：开 system_prompt 走 if 分支调 `get_system_prompt(ctx)`（`app.py:111`），这个组装器自己拼 prompt，会忽略前面 planning 累加进 `system_parts` 的 skills catalog 和 "use todo_write to plan"（`app.py:41-43`）——等于丢掉 planning 上下文。修复（`app.py:110`）：`ctx["extra"] = "\n\n".join(system_parts)`，把累计片段折叠进组装器的 `extra` 字段，注释明说"enabling the system-prompt assembler doesn't discard the planning/skills context"（`app.py:107-109`）。这是审查修复，体现"additive 装配也要防上下文丢失"。

**Q6：机制之间有依赖吗？**
A：挂载层面基本正交独立——每个 flag 独立、lazy import、各取挂载点。但有三个真实交互面要注意：(1) **system_prompt ↔ planning**：见 Q5，system_prompt 必须折叠 `system_parts`，否则丢 planning 上下文。(2) **pre_turn 顺序**：cron / memory 用 `insert(0)` 排在 todo / compact 前（Q2）。(3) **subagent 依赖 builtins**：子 agent registry 只含 builtins（Q4）。需要澄清的是：cron **并不依赖** persistence 的 task 工具——cron 自带 `schedule_cron` / `list_crons` / `cancel_cron`（`cron_specs`），靠自己的 daemon 线程和 pre_turn 注入 prompt 工作（`cron.py:85-108`），与 task 工具无代码依赖。

**Q7：如何测试全机制共存？**
A：靠 `state` dict（`app.py:17`）+ flag 组合。开全部 flag 构造 `Config`，`build_agent` 返回 `(loop, state)`，测试可直接读 `state["todo"]` / `["cron"]` / `["recovery"]` / `["background"]` / `["mcp"]` / `["skills"]` 断言内部状态，再驱动 `loop.run(history)` 观察端到端行为。隔离测试则只开一个 flag，因 lazy import 其他机制根本不加载，不会互相污染。还可 monkeypatch `llm_registry.make_client`（`app.py:15` 故意经模块对象访问，便于 patch）注入假 client。

**Q8：三阶段如何复用同一 build_agent？**
A：`build_agent` 是唯一装配入口（`app.py:10`），Phase 1/2/3 全靠 `Config` flag 区分，函数体不变。Phase 1/2 flag 默认 True（`config.py:16-19`），Phase 3 flag 默认 False（`config.py:21-27`）。Phase 3 的机制以新增 `if` 分支 additive 叠加（`app.py:63-101`），不动既有分支。所以同一函数：默认配置 = Phase 1/2 行为；开 Phase 3 flag = 加机制；全开 = 全机制 harness。循环本体 `AgentLoop`（`loop.py:7-88`）始终不变，机制只通过 6 挂载点接入。
