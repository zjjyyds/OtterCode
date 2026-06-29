# 05 · TodoWrite —— 先计划再执行

> 一句话定位：让 agent 执行前自主拆解步骤。todo_write 工具 + pre_turn 催更钩子。

## 一、整体架构定位

TodoWrite 机制解决的核心问题是：**没有计划的 agent 走哪算哪**。一个 LLM agent 在多步任务里如果直接闷头执行，很容易在第二步就忘了最初的目标、跳过必要环节、或者把已经做完的事重做一遍。OtterCode 的做法不是由框架强制铺一套流程，而是给模型一个"便签本"——`todo_write` 工具，让它在动手前自己把任务拆成带状态的步骤列表，并在执行过程中持续维护这份列表。

但光给工具不够：模型常常写完一次 todo 就再也不更新，便签本变成一次性草稿。所以机制配了第二条腿——一个 **pre_turn 催更钩子（nag hook）**。它挂在 `AgentLoop` 每轮 LLM 调用之前（`ottercode/core/loop.py:35-39`），数着模型已经几轮没碰过 todo 了；一旦连续超过阈值轮次没更新，就往对话里注入一条 `<reminder>Update your todos.</reminder>`，把模型"戳"一下。

两条腿一个主动一个被动：`todo_write` 是模型主动调用的工具，nag 是框架在模型偷懒时的被动提醒。两者通过共享同一个 `TodoState` 实例协作——工具写入时重置计数器，钩子每轮递增计数器、达到阈值就催。最终目标是提升多步任务的**完成率与步骤覆盖率**，而不引入任何对循环控制流的侵入（`AgentLoop.run()` 一行不改，见 mechanism s02）。

## 二、核心数据结构

全部定义在 `ottercode/planning/todo.py`。

```python
# ottercode/planning/todo.py:5-6
VALID_STATUSES = {"pending", "in_progress", "completed"}
NAG_THRESHOLD = 3
```

两个模块级常量。`VALID_STATUSES` 是 todo 项状态的合法枚举集合，供归一化时校验；`NAG_THRESHOLD = 3` 是催更阈值——连续 3 轮未更新就触发 nag。

```python
# ottercode/planning/todo.py:9-21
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
```

`TodoState` 是整个机制唯一的可变状态载体，两个字段：

- `current: list` —— 当前任务列表，每个元素是 `{"content": str, "status": str}` 形态的 dict。`status` 取 `pending` / `in_progress` / `completed` 三态之一。这是个**纯内存**列表，没有任何持久化逻辑（详见第五节）。
- `rounds_since_update: int` —— 距离上一次 `todo_write` 已经过了多少轮，是 nag 机制的计数器。

三个方法分工明确：`bump_rounds()` 每轮 +1（由 pre_turn 钩子调用）；`reset_rounds()` 归零（由 `todo_write` 工具调用，表示"模型刚更新过，计数清零"）；`should_nag()` 判断 `rounds_since_update >= NAG_THRESHOLD`，是催更的触发条件。**计数器只升不降，除非显式 reset**——这是 nag 能"自熄"的关键（见第五节）。

todo 项本身的形状由 `_normalize` 钉死：

```python
# ottercode/planning/todo.py:24-31
def _normalize(todos) -> list[dict]:
    out = []
    for t in todos:
        status = t.get("status", "pending")
        if status not in VALID_STATUSES:
            status = "pending"
        out.append({"content": t.get("content", ""), "status": status})
    return out
```

无论模型传进来什么花里胡哨的字段，`_normalize` 只保留 `content` 和 `status` 两个键，并对 `status` 做枚举校验——非法值（包括缺省）一律降级为 `pending`。`content` 缺省则为空串。这保证 `TodoState.current` 永远是干净同构的列表，下游不用再做防御性判断。

## 三、核心代码讲解

机制的三个公开入口是 `todo_spec`、`run_todo_write`、`make_pre_turn`，对应"注册工具 / 执行写入 / 装配钩子"三件事。

### 1. `run_todo_write`：归一化 + 重置计数器

```python
# ottercode/planning/todo.py:34-38
def run_todo_write(todos, state: TodoState) -> str:
    state.current = _normalize(todos)
    state.reset_rounds()
    n = len(state.current)
    return f"Updated {n} tasks"
```

这是工具真正干活的函数。两步：先用 `_normalize` 清洗入参覆盖 `state.current`，再调 `reset_rounds()` 把计数器清零——这一步是**工具与钩子之间的契约点**：模型每调一次 `todo_write`，就等于告诉框架"我刚维护过便签，别催我"。返回的 `f"Updated {n} tasks"` 会作为 `ToolResult.content` 回灌给模型，让它确认写入成功。

注意 `run_todo_write` 不做增量更新，而是**整体替换** `state.current`：模型每次调用都要传完整的任务列表（包括已完成项），而不是只传 diff。这与 schema 里 `todos` 是数组、整体必填的设计一致（见下文）。

### 2. `todo_spec`：注册 todo_write 工具

```python
# ottercode/planning/todo.py:41-55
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
                                                           "enum": ["pending", "in_progress", "completed"]}}},
                                            "required": ["content", "status"]}}},
         "required": ["todos"]},
        lambda todos: ToolResult(run_todo_write(todos, state)),
    )
```

`todo_spec` 是个**工厂**：吃一个 `TodoState`，吐一个绑定了该 state 的 `ToolSpec`。这样多个会话可以各自持有独立的 `TodoState`，互不干扰。返回的 `ToolSpec`（结构见 `ottercode/core/tools.py:13-18`）四件套：

- `name = "todo_write"` —— dispatch 查表的键。
- `description` —— 下发给 LLM 的工具说明，措辞是"Create and manage"，强调它是贯穿会话的持续维护工具，不是一次性脚手架。
- `input_schema` —— `todos` 是必填数组，每项是 object，`content`（string）和 `status`（string，enum 三态）都 required。schema 层就把合法状态枚举出来，配合 `_normalize` 做双重保险。
- `handler = lambda todos: ToolResult(run_todo_write(todos, state))` —— 闭包捕获 `state`。注意签名是 `lambda todos:`，只收 `todos` 关键字参数；`Registry.dispatch` 用 `spec.handler(**input)` 调用（`ottercode/core/tools.py:38`），所以模型传 `{"todos": [...]}` 时正好按关键字展开匹配。

handler 把 `run_todo_write` 的字符串返回包成 `ToolResult`（`content` 就是 `"Updated N tasks"`，`is_error` 默认 `False`），交给循环回灌。

### 3. `make_pre_turn`：催更钩子

```python
# ottercode/planning/todo.py:58-66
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

`make_pre_turn` 同样是工厂，返回一个闭包 `pre_turn(messages)`，签名正是 `AgentLoop` 期望的 `Callable[[list], None]`（`ottercode/core/loop.py:17`）。这个钩子在每轮 LLM 调用**之前**被调用（`ottercode/core/loop.py:35-37`），逻辑只有三行，但顺序很讲究：

1. `if state.should_nag() and messages:` —— 计数器达标**且** messages 非空才催。`and messages` 是个轻量保护：会话刚起步、消息列表还是空的时候不催（没东西可附着）。
2. 催更动作：往 `messages` 末尾 append 一条 `role=user` 的消息，内容是 `<reminder>Update your todos.</reminder>`，然后**立刻 `reset_rounds()`**。
3. 无论是否催更，最后都 `bump_rounds()`。

这里的"reset-then-bump"顺序是机制的核心设计决策，第五节专门展开。先说结论：reset 把计数器打断，避免 nag 一旦触发就每轮都催（无限催更）；随后的 bump 把"催更这一轮"本身计为下一轮周期的第 1 轮，让计数器干净重启。

钩子在 `app.py` 里被串进 `pre_turns` 列表，由一个聚合 `pre_turn(messages)` 顺序调用所有钩子（`ottercode/cli/app.py:115-117`）。`AgentLoop` 对钩子异常做了兜底——`pre_turn` 抛错只打 `[warn]` 到 stderr，不中断循环（`ottercode/core/loop.py:37-39`），所以即便 todo 状态出问题，agent 也不会因此卡死。

## 四、双重挂载：工具 + pre_turn

TodoWrite 是 OtterCode 里典型的"一个机制，两个挂载点"设计。挂载发生在 `ottercode/cli/app.py:27-34`：

```python
# ottercode/cli/app.py:31-34
todo_state = TodoState()
state["todo"] = todo_state
registry.register(todo_spec(todo_state))
pre_turns.append(todo_pre(todo_state))
```

四行干了两件事，且**共享同一个 `todo_state` 实例**：

- `registry.register(todo_spec(todo_state))` —— 把 `todo_write` 注册成工具。这是**模型主动通道**：模型在生成 tool_use 时主动调用，框架不干预时机。
- `pre_turns.append(todo_pre(todo_state))` —— 把 nag 钩子挂进 pre_turn 链。这是**框架被动通道**：每轮 LLM 调用前框架自动跑，模型感知不到。

两者通过共享的 `todo_state` 协作，配合关系是一条清晰的反馈环：

1. 模型调 `todo_write` → `run_todo_write` → `reset_rounds()` → 计数器归零 → `should_nag()` 为 False → 钩子不催。
2. 模型连续多轮不调 `todo_write` → 钩子每轮 `bump_rounds()` → 计数器累加到 `NAG_THRESHOLD` → `should_nag()` 为 True → 钩子注入 reminder + reset → 计数器重新从 1 走起。
3. 模型看到 reminder，下次大概率会调 `todo_write` 更新进度 → 回到步骤 1。

两个挂载点一显一隐：工具是"显"的，模型知道自己在用；pre_turn 是"隐"的，框架在背后兜底。这种分工让机制既尊重模型自主性（计划是模型自己写的），又有兜底（模型忘了框架提醒）。同时它把"是否需要计划"这件事交给了模型判断——简单单步任务模型大可一次 `todo_write` 都不调，nag 最多每几轮戳一下、不阻塞执行；复杂多步任务模型自然会维护便签。这是机制不侵入循环控制流的具体体现：`AgentLoop.run()` 的三阶段循环完全不知道 todo 的存在，它只看到一个普通工具和一个普通 pre_turn 钩子。

另外，系统提示里还有一句轻量引导（`ottercode/cli/app.py:43`）：`"Before multi-step tasks, use todo_write to plan."`。这是第三个挂载点——system prompt 层的"软引导"，让模型在会话开始就知道有这个工具、该什么时候用。三者合力：system 引导（告诉该用）+ 工具（让能用）+ nag（催着用）。

## 五、关键设计决策

### 1. reset-then-bump：防止 nag 轮重复计数 / 无限催更

这是 `make_pre_turn` 里最微妙的一处。看 `ottercode/planning/todo.py:60-65`：nag 分支里先 `reset_rounds()`，分支外再无条件 `bump_rounds()`。

**为什么必须 reset？** 如果 nag 分支里不 reset，`rounds_since_update` 是个只增不减的计数器（`bump_rounds` 只做 `+=1`）。一旦它跨过 `NAG_THRESHOLD=3`，`should_nag()` 就**永远为 True**——之后每一轮 pre_turn 都会注入一条 reminder，nag 变成每轮一催的垃圾轰炸，且 reminder 会越堆越多污染上下文。reset 是"自熄"开关：催一次就把计数器打断，下一轮得重新攒够 3 轮才会再催，把 nag 限频到"每 3 轮 neglect 最多催 1 次"。

**为什么 reset 之后还要 bump？** nag 触发轮里，reset 把计数器清零，随后无条件 bump 又把它推到 1。这等价于把"催更这一轮"算作下一轮 neglect 周期的第 1 轮。结果是稳定的 3 轮节拍：催（rounds→1）→ 静默（→2）→ 静默（→3）→ 催（reset→1）。如果 reset 后不 bump（停在 0），节拍会变成 4 轮一次，催得更稀。当前选择是更积极一点的 3 轮节拍，且保证计数器永远 ≥1（不会出现"刚催完下一轮立刻又达标"的退化）。

### 2. status 枚举的双重校验

`status` 合法性在两处把关：一是 schema 层 `enum: ["pending", "in_progress", "completed"]`（`ottercode/planning/todo.py:50-51`），让 LLM 在生成时就知道只能选这三个；二是 `_normalize` 里 `if status not in VALID_STATUSES: status = "pending"`（`ottercode/planning/todo.py:28-29`），对模型万一绕过 schema 传进来的脏数据做兜底。schema 是"事前约束"，normalize 是"事后清洗"，两层防御确保 `TodoState.current` 永远干净。

### 3. 纯内存状态，不持久化

`TodoState` 是个普通 `@dataclass`，没有 `__post_init__`、没有磁盘读写、没有序列化。`current` 和 `rounds_since_update` 都只活在进程内存里，会话结束即消失。这是有意的：todo 是**单会话的规划便签**，不是跨会话的任务台账。跨会话的持久任务有另一套机制（`enable_persistence` 下的 `persistence/tasks` + `BackgroundRunner`，见 `ottercode/cli/app.py:49-56`），职责分开。便签不落盘的好处是零 I/O、零一致性问题、重启即干净；代价是断线就得重写——对规划便签这个定位来说可以接受。

### 4. reminder 注入为 user 消息，而非 system

`make_pre_turn` 把 reminder 作为 `{"role": "user", "content": "<reminder>...</reminder>"}` 追加（`ottercode/planning/todo.py:62-63`），而不是改 system prompt。原因有二：

- **通道限制**：`AgentLoop` 的 system prompt 在构造时固定（`ottercode/core/loop.py:16-17, 42`，`client.create(msgs, self.system, ...)`），pre_turn 钩子只能拿到可变的 `messages` 列表，动不了 system。要中途插入指导，user 角色是 messages 列表里唯一合适的载体。
- **注意力效果**：system prompt 是会话开头一次性铺好的背景，模型在多轮之后容易"看疲"；中途以 user 身份插入的 `<reminder>` 更接近"用户追加指令"，在上下文里位置更新、更显眼，更容易把模型拉回正轨。`<reminder>` 标签是对内容语义的轻量标注，便于模型识别这是框架提示而非真实用户输入。

### 5. todo_write 是工具而非框架强制

机制始终把"要不要计划"的决定权留给模型。`todo_write` 是个普通工具，模型可以选择不调；nag 只是个 user 消息提醒，不是阻断——模型完全可以忽略 reminder 继续干活，循环不会因此停下。这种"鼓励而非强制"的设计避免了硬塞规划流程伤害简单任务：一句"改个 typo"如果还要强制走 todo 拆解，纯属开销。强制规划的代价是灵活性，OtterCode 选择用 reminder 软推 + system 引导来提升使用率，而不是用框架强约束。

## 六、面试可能问到的问题

**Q1：为什么"先计划"能提升 agent 完成率？背后是什么机制？**
让模型在执行前显式拆解步骤，本质是逼它做一次"任务结构化"。拆解过程中模型必须想清楚有哪些子目标、依赖关系、完成判据，这些一旦写进 `todo_write` 就成了可对照的检查表。执行时每完成一项就标 `completed`，未完成的 `pending`/`in_progress` 一直可见——这相当于给工作记忆加了一个外部锚点，抵消 LLM 在长上下文里"忘了还有几步没做"的衰减。nag 钩子进一步保证便签不会写一次就烂尾，让"对照检查"持续生效。OtterCode 的实现里这个检查表就是 `TodoState.current`（`ottercode/planning/todo.py:11`），每轮可通过 reminder 重新进入模型视野。

**Q2：nag 机制如何避免"一旦触发就无限催更"？**
靠 `make_pre_turn` nag 分支里的 `reset_rounds()`（`ottercode/planning/todo.py:64`）。`rounds_since_update` 是只增计数器，`bump_rounds` 只做 `+=1`；如果不 reset，跨过 `NAG_THRESHOLD=3` 后 `should_nag()` 恒为 True，每轮都催、reminder 越堆越多。reset 把计数器打断，催一次就清零（再 bump 到 1），下一轮得重新攒够 3 轮 neglect 才再催，从而把 nag 限频到稳定的 3 轮一催。换言之，reset 是 nag 的"自熄"开关。

**Q3：为什么 todo 是工具，而不是框架强制的流程步骤？**
因为强制规划会伤害简单任务。一个"改 typo""读个文件"的请求如果被强制走"先 todo_write 拆解再执行"，纯属无谓开销和延迟。把 todo 做成工具 + system 引导（`ottercode/cli/app.py:43`）+ nag 软推，是把"是否需要计划"的判断权交给模型：复杂多步任务模型自然会用，简单任务可以不用。框架只在不更新时温和提醒，不阻断执行。这也符合 OtterCode "机制挂载不侵入循环"的总线设计——`AgentLoop.run()` 不因 todo 存在而多一个分支。

**Q4：reminder 为什么作为 user 消息注入，而不是写进 system prompt？**
两个原因。一是通道：system prompt 在 `AgentLoop` 构造时固定（`ottercode/core/loop.py:16-17`），pre_turn 钩子只拿到 `messages` 列表，物理上动不了 system。二是注意力：system 是会话开头的背景，多轮后模型容易"看疲"；中途以 user 身份追加的 `<reminder>`（`ottercode/planning/todo.py:62-63`）位置更新、更显眼，更像"用户追加指令"，更容易把模型拉回正轨。`<reminder>` 标签本身只是对内容语义的轻量标注。

**Q5：TodoState 为什么不持久化？断线重连怎么办？**
因为 todo 的定位是**单会话规划便签**，不是跨会话任务台账。`TodoState` 是纯内存 `@dataclass`（`ottercode/planning/todo.py:9-12`），零 I/O、零一致性问题。跨会话的持久任务由另一套机制（`enable_persistence` 下的 `persistence/tasks` + `BackgroundRunner`，`ottercode/cli/app.py:49-56`）负责，职责分开。断线重连对规划便签来说就是"重写一份"——开销可接受，因为便签是过程性辅助，不是产出物本身。强行持久化反而要处理状态迁移、并发写、与已完成项的同步等复杂度，收益不抵成本。

**Q6：TodoWrite 和 persistence/tasks 这套 Task System 有什么区别？**
定位不同。TodoWrite 是**模型驱动的规划便签**：由模型自己 `todo_write` 创建和维护、纯内存、单会话、只是辅助模型自己记步骤，不执行任何东西。Task System 是**系统驱动的后台任务机制**：通过 `BackgroundRunner` 真正异步执行任务、可持久化、跨会话存活（`ottercode/cli/app.py:49-56`）。前者是"模型的待办便签"，后者是"框架的后台作业"。一个 todo 项标 `completed` 只意味着模型声明"这步我做了"，不会触发任何执行；一个 task 则是真实跑起来的工作单元。

**Q7："连续多轮没更新"具体是怎么检测的？计数器在哪个时点变化？**
靠 `rounds_since_update` 计数器。时序是：每轮 LLM 调用**之前**，`AgentLoop` 调 pre_turn 钩子（`ottercode/core/loop.py:35-37`），钩子末尾无条件 `bump_rounds()`（`ottercode/planning/todo.py:65`）让计数器 +1；如果模型在该轮调用了 `todo_write`，`run_todo_write` 里的 `reset_rounds()`（`ottercode/planning/todo.py:36`）会把计数器清零。所以计数器测的是"自上次 todo_write 以来经过了多少轮 pre_turn"。当某轮 pre_turn 开头检查 `should_nag()`（即 `rounds_since_update >= 3`）为 True 时触发催更。也就是说，连续 3 轮没调 todo_write，第 4 轮开头就会催。

**Q8：如果模型就是不肯调 todo_write，甚至忽略 reminder，机制会怎样？**
不会崩，只会退化。nag reminder 是 user 消息，不是阻断，模型可以无视它继续干活，`AgentLoop.run()` 照常推进。最坏情况是模型全程不计划，便签本为空，nag 每 3 轮戳一次但都被忽略——agent 仍能完成任务，只是少了规划辅助、完成质量可能下降。这是"鼓励而非强制"设计的必然代价：机制把使用率交给 system 引导（`ottercode/cli/app.py:43`）和 reminder 软推，不保证 100% 采用。如果要更强约束，可以在 pre_tool_use 钩子里对"未建 todo 就调执行类工具"做拦截，但 OtterCode 当前没这么做，刻意保留了模型的自主判断空间。
