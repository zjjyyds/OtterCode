# 12 · Task System —— 任务持久化与依赖图

> 一句话定位：大目标拆成小任务，排好序，落盘持久化。带依赖图（blockedBy）支持断点恢复和多 agent 协作。

## 一、整体架构定位

TodoWrite 解决的是"单会话内模型自己记步骤"的问题，但它有两个硬伤：**状态纯内存、会话一结束便签就没了**；而且它只是模型的辅助便签，不表达任务之间的先后依赖，也没有"认领"概念，撑不起多个 agent 协同拆一个大目标。Task System 这套机制就是冲着这两个缺口来的。

它的定位是**系统驱动的持久化任务台账**：每个 `Task` 落盘成 `.tasks/{id}.json`，重启不丢；任务之间用 `blockedBy` 串成一张依赖图，`can_start` 充当拓扑序 gate，保证后置任务不会在前置未完成时被启动；`owner` 字段让任务可以被某个 agent "认领"，`complete_task` 在收尾时还会扫描并报告哪些任务因此被新解锁——这是 team 模式下多 agent 自治认领的基础（`ottercode/team/board.py:10-16` 直接复用 `list_tasks`/`can_start`/`claim_task`）。

这套机制只在 `config.enable_persistence` 打开时挂载（`ottercode/cli/app.py:49-56`），把 5 个工具注册进 registry。它和 TodoWrite 不是替代关系而是分工：TodoWrite 是模型私人的规划便签（过程辅助、单会话），Task System 是框架共享的任务台账（产出物、跨会话、可协作）。两者通过不同的开关独立启用，职责正交。

## 二、核心数据结构

全部定义在 `ottercode/persistence/tasks.py`。

```python
# ottercode/persistence/tasks.py:11-19
@dataclass
class Task:
    id: str
    subject: str
    description: str = ""
    status: str = "pending"            # pending | in_progress | completed
    owner: str | None = None
    blockedBy: list = field(default_factory=list)
    worktree: str | None = None
```

`Task` 是整个机制唯一的实体，7 个字段，三层语义：

- **标识层**：`id` 是任务主键，由 `create_task` 用"时间戳 + 随机数"生成（见第三节），全局唯一且带时序信息；`subject` 是一句话标题，`description` 是详细说明。`subject` 是 `create_task` 的必填项（schema 里 `required: ["subject"]`，`tasks.py:95`），`description` 可空。
- **状态层**：`status` 取 `pending` / `in_progress` / `completed` 三态（`tasks.py:16`），与 TodoWrite 的状态枚举同名同义，但这里的状态机由 `claim_task` / `complete_task` 显式驱动而非模型自由声明；`owner` 记录是谁认领了这个任务，未认领时为 `None`。`owner` 是多 agent 协作的关键——它把"任务正在被谁做"从隐式的"谁在跑"变成显式的台账字段。
- **结构层**：`blockedBy` 是依赖列表，元素是其他任务的 `id`，构成依赖图的边；`worktree` 预留 worktree 路径，为任务级 Worktree 隔离留接口（当前 `create_task` 不填，默认 `None`，由 team/worktree 侧按需写入）。

持久化路径由两个私有 helper 钉死：

```python
# ottercode/persistence/tasks.py:22-29
def _tasks_dir() -> Path:
    d = workdir() / ".tasks"
    d.mkdir(parents=True, exist_ok=True)
    return d

def _task_path(task_id: str) -> Path:
    return _tasks_dir() / f"{task_id}.json"
```

`workdir()` 返回进程工作目录（`ottercode/paths.py:7`），任务全部存在 `<workdir>/.tasks/{id}.json`。`_tasks_dir` 用 `mkdir(parents=True, exist_ok=True)` 做了幂等建目录——首次创建任务时自动起目录，已存在则不报错。一个任务一个文件，文件名即 `id`，`load_task` 用 `p.stem`（`tasks.py:51`）反推 id 回读，文件名与 id 单向一一对应。

## 三、核心代码讲解

机制对外暴露三类能力：CRUD、依赖检查、状态机推进，最后统一由 `task_specs` 包装成 5 个工具。

### 1. CRUD：创建 / 保存 / 读取 / 列举

```python
# ottercode/persistence/tasks.py:32-38
def create_task(subject: str, description: str = "",
                blockedBy: list | None = None) -> Task:
    task = Task(id=f"task_{int(time.time())}_{random.randint(0, 9999):04d}",
                subject=subject, description=description,
                blockedBy=blockedBy or [])
    save_task(task)
    return task
```

`create_task` 是唯一的构造入口。`id` 用 `f"task_{int(time.time())}_{random.randint(0, 9999):04d}"` 拼出来——秒级时间戳 + 0~9999 的 4 位零填充随机数。时间戳保证大致时序递增、肉眼可读；随机数消解同一秒内并发创建的碰撞。注意 `blockedBy` 参数用 `blockedBy or []` 归一化：调用方传 `None` 时落成空列表，避免可变默认参数陷阱（这里没用 `None` 默认值再 `or []` 是 dataclass `field(default_factory=list)` 之外的另一处防御）。构造完立刻 `save_task` 落盘，所以 `create_task` 返回的 `Task` 一定已经持久化。

```python
# ottercode/persistence/tasks.py:41-43
def save_task(task: Task) -> None:
    _task_path(task.id).write_text(
        json.dumps(asdict(task), indent=2), encoding="utf-8")
```

`save_task` 是全机制唯一的写盘路径，所有状态变更最终都汇聚到这里。`asdict(task)` 把 dataclass 递归转成普通 dict，`json.dumps(..., indent=2)` 缩进美化——这让 `.tasks/*.json` 直接 `cat` 就能读、用编辑器就能改，对调试和人工干预很友好（见第五节"文件持久化"决策）。整文件覆盖写（`write_text`），没有读-改-写的合并逻辑，所以"最后一次写生效"。

```python
# ottercode/persistence/tasks.py:46-51
def load_task(task_id: str) -> Task:
    return Task(**json.loads(_task_path(task_id).read_text(encoding="utf-8")))

def list_tasks() -> list[Task]:
    return [load_task(p.stem) for p in _tasks_dir().glob("*.json")]
```

`load_task` 用 `Task(**json.loads(...))` 直接展开重建——能这么写，靠的是 `save_task` 用 `asdict` 写出的字段集与 `Task` 构造器参数完全对齐，没有多余键也没有缺键。`list_tasks` 用 `glob("*.json")` 枚举目录下所有任务文件，取 `p.stem`（去掉 `.json` 后缀）当 id 回读，所以列举不依赖任何索引文件，新增任务只要文件落盘就自动可见。

### 2. 依赖检查：`can_start`

```python
# ottercode/persistence/tasks.py:54-61
def can_start(task_id: str) -> bool:
    task = load_task(task_id)
    for dep in task.blockedBy:
        if not _task_path(dep).exists():
            return False
        if load_task(dep).status != "completed":
            return False
    return True
```

`can_start` 是依赖图的拓扑序 gate。它检查 `task.blockedBy` 里**每一个**依赖：依赖的任务文件必须存在（`_task_path(dep).exists()`），且其 `status` 必须是 `completed`。任意一个依赖不存在或未完成，立即返回 `False`；全部满足才返回 `True`。注意两道关的顺序：先判存在再判状态，避免对不存在的依赖调 `load_task` 抛 `FileNotFoundError`。空 `blockedBy` 的任务（无依赖）循环不执行，直接返回 `True`——所以根任务永远可启动。

### 3. 状态机：`claim_task` / `complete_task`

```python
# ottercode/persistence/tasks.py:64-73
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
```

`claim_task` 推动状态机 `pending → in_progress`，是认领动作的核心。两道前置检查顺序很讲究：

1. **状态检查**（`tasks.py:66-67`）：`status != "pending"` 直接拒绝。这挡住三类非法认领：已认领未完成的（`in_progress`）、已完成的（`completed`）、以及任何异常状态。返回串里带上当前 status，方便调用方诊断。
2. **依赖检查**（`tasks.py:68-69`）：`can_start` 为 False 拒绝，防止抢跑前置未完成的任务。

两道都过，才把 `status` 置 `in_progress`、`owner` 记成调用方（默认 `"agent"`），`save_task` 落盘，返回 `f"Claimed {task_id}"`。`owner` 默认值是 `"agent"`，但 team 模式下 `board.py:38` 调用时传的是 agent 名字 `name`，从而把具体哪个 agent 记进台账。

```python
# ottercode/persistence/tasks.py:76-84
def complete_task(task_id: str) -> str:
    task = load_task(task_id)
    if task.status != "in_progress":
        return f"Task {task_id} not in_progress"
    task.status = "completed"
    save_task(task)
    unblocked = [t.id for t in list_tasks()
                 if task_id in t.blockedBy and can_start(t.id)]
    return f"Completed {task_id}" + (f"; unblocked: {unblocked}" if unblocked else "")
```

`complete_task` 推动 `in_progress → completed`。先查状态：只有 `in_progress` 的任务能完成（`tasks.py:78-79`），挡住重复完成和完成未认领任务。置 `completed` 落盘后，做了一件关键的事——**扫描新解锁的任务**：遍历所有任务，找出 `blockedBy` 里包含本任务 id、且 `can_start` 现在为 True 的任务，收集进 `unblocked` 列表，拼进返回串。这个"完成即报告解锁"的设计，让调用方（尤其是 team lead）立刻知道下游有哪些任务可以派活了，是多 agent 自治认领链路能接力下去的信号机制。注意 `can_start(t.id)` 会重新评估依赖——本任务刚标 `completed`，所以那些只差本任务一个依赖的下游任务此刻 `can_start` 翻 True，正好被捕获。

### 4. 工具封装：`task_specs`

```python
# ottercode/persistence/tasks.py:87-114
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

`task_specs` 是个无参工厂，一次吐出 5 个 `ToolSpec`（结构见 `ottercode/core/tools.py:13-18`），对应 create / list / get / claim / complete 五个动作。几个值得注意的细节：

- **`create_task` 工具的返回**（`tasks.py:96-97`）：handler 调 `create_task(...)` 拿到 `Task` 对象，但返回给模型的是 `asdict(...)["id"]`——只回灌 id。模型拿到 id 才能在后续 `claim_task` / `complete_task` 里引用这个任务，id 是贯穿整套工具的引用主键。
- **`list_tasks` 工具的格式化**（`tasks.py:100-101`）：不回原始 JSON，而是拼成 `{id} [{status}] {subject}` 的人读摘要，且用 `... or "(no tasks)"` 处理空列表，避免模型拿到空串困惑。
- **`get_task` 工具**（`tasks.py:102-105`）：封装 `load_task`，`json.dumps(..., ensure_ascii=False)` 保证中文 description 不被转义成 `\uXXXX`。注意它没有独立的 `get_task` 函数，而是直接在 lambda 里调 `load_task`。
- **`claim_task` 工具**（`tasks.py:106-109`）：用默认 `owner="agent"`，因为模型单会话场景下不知道自己是"谁"；真正带名字认领发生在 team 模式的 `board.py:38`，那里直接调函数而非走工具。
- **schema 一致性**：所有需要 id 的工具（get/claim/complete）都 `required: ["task_id"]`，`create_task` 只 `required: ["subject"]`，`description` 和 `blockedBy` 可选。handler 签名与 schema 字段一一对应，靠 `Registry.dispatch` 的 `spec.handler(**input)`（`ottercode/core/tools.py:38`）按关键字展开匹配。

## 四、依赖图与多 agent 协作

`blockedBy` 字段把一组 `Task` 串成一张有向图：边 `A.blockedBy ∋ B` 表示"A 依赖 B"，B 必须先完成。如果这张图无环，它就是一个 DAG，`can_start` 就是在做拓扑序检查——一个任务可启动当且仅当它的所有前驱都已完成。这是任务能按正确顺序推进的数学保证：根任务（无依赖）总是可启动，每完成一个任务，依赖它的下一批任务里满足条件者就被解锁，整张图沿拓扑序逐层消解。

`complete_task` 的"新解锁扫描"（`tasks.py:82-83`）是这个消解过程的信号塔。每完成一个任务，它主动报告哪些下游任务因此翻成了可启动状态。对单 agent，这只是个提示；对 team 模式，这是 lead 重新派活、或者 idle agent 重新认领的触发依据。

多 agent 协作的关键链路在 `ottercode/team/board.py`，它直接复用本模块的三个原语：

```python
# ottercode/team/board.py:10-16
def scan_unclaimed_tasks() -> list[dict]:
    out = []
    for t in list_tasks():
        if t.status == "pending" and t.owner is None and can_start(t.id):
            out.append({"id": t.id, "subject": t.subject,
                        "description": t.description, "worktree": t.worktree})
    return out
```

`scan_unclaimed_tasks` 用三重条件筛"可被认领"的任务：`status == "pending"`（还没人做）、`owner is None`（没被认领）、`can_start(t.id)`（依赖已满足）。这三个条件缺一不可——`pending` 是状态机层面可推进，`owner is None` 是协作层面没被占，`can_start` 是依赖图层面绿灯。三者合起来就是一个"拓扑序里当前可派发"的任务集合。

```python
# ottercode/team/board.py:36-40
unclaimed = scan_unclaimed_tasks()
if unclaimed:
    result = claim_task(unclaimed[0]["id"], name)
    if "Claimed" in result:
        return "work"
```

`idle_poll` 里，一个 idle 的 agent 轮询时扫到可认领任务就 `claim_task(..., name)` 把自己的名字记进 `owner`，认领成功（返回串含 `"Claimed"`）就去干活。这就是 team 的**自治认领**：没有中心调度器派单，每个 agent 自己扫任务板、自己认领、自己完成。`complete_task` 报告的新解锁任务又会被下一个 idle agent 扫到——整张依赖图就这样被多个 agent 沿拓扑序接力消解掉。`owner` 字段是这套自治机制能跑起来的前提：它让"这个任务有人在做"成为可查询的共享状态，避免两个 agent 抢同一个活。

## 五、关键设计决策

### 1. 文件持久化而非数据库

任务存成 `.tasks/{id}.json` 平文件（`tasks.py:41-43`），没用 SQLite 或任何 DB。理由很务实：任务量级小（一个工作目录几十个任务顶天），读改查频率低，平文件的收益远大于开销——`cat` 能看、编辑器能改、`git diff` 能追踪、出问题手动删个 json 就能修。引入 DB 要额外管 schema 迁移、连接、并发锁，对一个 agent 任务台账是过度设计。代价是**并发写没有事务保护**（见第六节 Q5），但当前场景下多 agent 认领冲突的概率和影响都可控，用简单换复杂度是合算的。

### 2. id = 时间戳 + 随机数

`f"task_{int(time.time())}_{random.randint(0, 9999):04d}"`（`tasks.py:34`）。不用 UUID 是因为任务 id 要给人读、给模型引用——`task_1719876543_0042` 比 `task_550e8400-e29b-...` 友好得多，且时间戳自带时序，`list_tasks` 按文件名排序就大致按创建顺序。随机数仅消解同一秒并发创建的碰撞，4 位（0~9999）对单工作目录的并发量足够。这是个"够用就好"的选择：不保证全局唯一（理论上同秒同随机数会撞），但碰撞概率极低且碰撞后果只是后写覆盖先写，可接受。

### 3. `asdict` 序列化保证读写对齐

`save_task` 用 `asdict(task)` 写、`load_task` 用 `Task(**json.loads(...))` 读（`tasks.py:43, 47`）。这种"写用 asdict、读用 **展开"的对偶写法，要求落盘的字段集合与 `Task` 构造器参数**完全一致**——多一个键 `Task(**...)` 会报意外参数，少一个键会用默认值。dataclass 的字段定义就是这份契约的单一事实来源，新增字段只要给默认值（如 `worktree: str | None = None`），老文件读回来自动补默认，前向兼容。`indent=2` 的美化写则兼顾了人工可读。

### 4. `worktree` 字段为 Worktree 隔离预留

`Task.worktree` 默认 `None`（`tasks.py:19`），`create_task` 也不填它。它存在的意义是给"一个任务一个 git worktree"的隔离模式留接口：team 模式下若要让不同 agent 在独立工作树里改同一份代码，可以把 worktree 路径记进任务，`scan_unclaimed_tasks` 也已经把它带进返回（`board.py:15`），下游认领后可据此切换工作目录。当前 `tasks.py` 本身不消费这个字段，它是面向 team/worktree 模块的扩展点。

### 5. `claim_task` 的幂等检查

`claim_task` 两道前置检查（`tasks.py:66-69`）让重复认领安全：对已 `in_progress` 的任务再 claim 会返回 `not pending` 错误串而非覆盖 owner；对依赖未满足的会返回 `blocked` 错误串。这是应用层的幂等保证——同一个 agent 误调两次 claim 不会把 owner 改乱，对已完成的任务 claim 也不会"复活"它。注意 `board.py:39` 用 `"Claimed" in result` 判断成功，正是依赖这套错误串约定：只有真正认领成功才返回 `"Claimed {id}"`，其他都是诊断信息。

## 六、面试可能问到的问题

**Q1：为什么用文件存任务，不用数据库？**
任务台账的特征是"量小、读写不频繁、要给人看给人改"。平文件 `.tasks/{id}.json`（`tasks.py:41-43`）直接 `cat` 可读、编辑器可改、`git diff` 可追踪、出问题删一个 json 就能修，调试和人工干预成本极低。引入 SQLite 要额外处理 schema 迁移、连接管理、并发锁，对一个工作目录几十个任务的场景是过度设计。代价是并发写没有事务/行锁保护（见 Q5），但多 agent 认领冲突概率低、后果可控（最后一次写生效），用简单换复杂度是合算的。这是个典型的"按场景选基础设施"的判断，不是技术落后。

**Q2：依赖图如何防环？`blockedBy` 成环会怎样？**
代码**不主动防环**。`can_start`（`tasks.py:54-61`）只做存在性和 completed 检查，不做环检测。如果 `A.blockedBy=[B]` 且 `B.blockedBy=[A]`，两者互相依赖：A 等 B 完成、B 等 A 完成，`can_start` 对两者都永远返回 False，两个任务都永远停在 `pending` 谁也启动不了——这是**死锁而非崩溃**。`create_task` 接受任意 `blockedBy`，不校验是否成环，防环是调用方（写任务拆解的 lead）的责任。这是一个有意的取舍：环检测要在每次 `create_task` 时做一次 DFS，对正常无环场景是纯开销；而环的后果是"任务不动"而非数据损坏，人工很快能发现并修依赖。如果要做，可以在 `create_task` 里加一次从新边出发的可达性检查，但当前没做。

**Q3：`can_start` 具体检查什么？为什么先判存在再判状态？**
检查 `task.blockedBy` 里每个依赖：依赖的任务文件必须存在，且 `status == "completed"`，全满足才 True（`tasks.py:56-60`）。先 `_task_path(dep).exists()` 再 `load_task(dep).status`，顺序不能反——如果依赖的 id 指向一个不存在的任务（比如手误写错 id 或依赖任务被删），先判存在可以直接返回 False；若直接 `load_task(dep)` 会抛 `FileNotFoundError` 中断整个 `can_start`。这是防御性顺序：把"依赖缺失"当成"依赖未满足"的子情形处理，让脏数据降级为"任务不可启动"而非异常。空 `blockedBy` 的任务循环不执行，直接 True，所以根任务永远可启动。

**Q4：`claim_task` 和 `complete_task` 的状态机是怎样的？为什么 `complete` 要求 `in_progress`？**
状态机是 `pending →(claim)→ in_progress →(complete)→ completed`，单向不可逆。`claim_task`（`tasks.py:64-73`）要求 `status == "pending"` 且 `can_start`，通过后置 `in_progress` + 记 owner；`complete_task`（`tasks.py:76-84`）要求 `status == "in_progress"`，通过后置 `completed` 并报告新解锁任务。`complete` 之所以要求 `in_progress` 而非"任意状态都能完成"，是为了强制走完认领流程：一个任务必须先被某个 agent 认领（owner 落实）、声明在做（in_progress），才能被声明完成。这防止"跳过认领直接完成一个 pending 任务"——那种情况下 owner 是 None，台账上会留下"一个没人认领却已完成的任务"，破坏 owner 的可信度。同时这也挡住重复完成：已 `completed` 的再 complete 返回 `not in_progress` 错误。两个函数的拒绝分支都把当前 status 拼进返回串，方便诊断。

**Q5：多个 agent 同时 claim 同一个任务怎么办？有竞态吗？**
有，这是个真实的设计局限。`claim_task` 是 load → check → save 三步（`tasks.py:65-72`），**不是原子的**，没有文件锁或 CAS。两个 agent 同时扫到同一个 pending 任务（`board.py:36-38` 的并发轮询），都 load 到 `status=pending`，都通过检查，都 `save_task` 各自写自己的 owner——最后一次写覆盖前一次，结果是文件里只留一个 owner，但两个 agent 都以为自己认领成功（都收到了 `"Claimed"` 返回串），都会去干这个活。`if task.status != "pending"` 这道检查（`tasks.py:66`）只能挡住**串行**的重复认领（一个写完另一个再读），挡不住**并发**的 TOCTOU。当前缓解靠的是 team 轮询有 `IDLE_POLL_INTERVAL=5` 秒间隔（`board.py:6, 25`）、agent 数量少、碰撞窗口小；真要修需要在 `claim_task` 里加文件锁（`fcntl.flock`）或改用原子 rename/CAS（写临时文件再 `os.replace`，写前重读校验）。这是个已知的技术债，面试时诚实指出局限比粉饰更得分。

**Q6：任务怎么和 Worktree 绑定？`worktree` 字段是干什么的？**
`Task.worktree`（`tasks.py:19`）是个预留字段，默认 `None`，`create_task` 不填它。它的设计意图是支持"一任务一工作树"的隔离模式：team 模式下若要让多个 agent 在独立的 git worktree 里并行改代码而不互相踩，可以把每个任务绑定的 worktree 路径记进这个字段。`scan_unclaimed_tasks`（`board.py:14-15`）已经把 `worktree` 带进返回结果，下游 agent 认领后可据此切换工作目录再开工。当前 `tasks.py` 模块本身不消费 `worktree`（不读不写逻辑依赖它），它纯粹是面向 `ottercode/team/worktree` 模块的扩展点——task 负责存，worktree 侧负责用。这是"字段先行、消费后置"的接口预留设计。

**Q7：断点恢复怎么做？进程崩了正在跑的任务怎么办？**
靠的是**落盘即恢复点**。每个状态变更都立刻 `save_task`（`claim_task` 的 `tasks.py:72`、`complete_task` 的 `tasks.py:81`），所以任意时刻磁盘上的 `.tasks/*.json` 就是任务的真实状态快照。进程崩了重启后，`list_tasks()` 重新 glob 读回全部任务，依赖图关系（blockedBy）和已完成状态（completed）都在，`can_start` 重新求值即可继续推进 pending 任务——这就是"断点恢复"：不用专门存检查点，文件就是检查点。**但要诚实指出一个 gap**：一个 agent 崩在 `in_progress` 的任务，磁盘上会留下 `status=in_progress, owner=某agent`，而代码里**没有 reaper 把孤儿 in_progress 任务重置回 pending**。`claim_task` 又只认 `pending`，所以这个任务会卡死在 `in_progress` 谁也认领不了。当前需要人工把它改回 `pending`（平文件的好处：编辑器改一下即可）。要做自动恢复，得加一个"启动时扫描 in_progress 但 owner 已失联的任务并重置"的逻辑，目前没实现。这是持久化状态机典型的"孤儿任务"问题。

**Q8：和 TodoWrite 有什么区别？为什么需要两套？**
两者都叫"任务"、都有 pending/in_progress/completed 三态，但定位完全不同。TodoWrite（机制 s05）是**模型驱动的单会话规划便签**：由模型自己调 `todo_write` 创建维护、`TodoState` 纯内存、会话结束即消失、只是辅助模型记步骤不执行任何东西，一个 todo 项标 completed 只意味着模型声明"这步做了"。Task System 是**系统驱动的跨会话任务台账**：`Task` 落盘 JSON 跨会话存活、有依赖图（blockedBy）、有 owner 认领、`complete_task` 会报告解锁、被 team 模块真正用来驱动多 agent 协作（`board.py`）。一个是"模型自己的草稿纸"，一个是"团队共享的看板"。需要两套是因为它们解决不同问题：规划便签要轻、要快、要随会话生灭；任务台账要持久、要协作、要表达依赖。强行合并会让便签背上持久化和依赖的复杂度，或让台账失去便签的轻灵，所以 OtterCode 让它们正交分工、各自独立开关（TodoWrite 默认行为，Task System 走 `enable_persistence`，`app.py:49-56`）。
