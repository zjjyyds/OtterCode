# 17 · Autonomous Agents —— 自治任务板

> 一句话定位：队友自己看板，有活就认领。不需要领导逐个分配，自组织。

## 一、整体架构定位

Task System（机制 s12）解决的是"任务落盘 + 依赖图 + owner 认领"的数据层问题，但它本身不回答一个更上层的问题：**一群 teammate 干完手头的活之后，下一个活从哪来？** 最直觉的答案是让一个中央 dispatcher（lead）逐个派单——谁空了就给它塞一个 task。这条路能跑，但有个硬伤：lead 成了单点瓶颈，它必须持续跟踪每个 teammate 的忙闲状态、维护一个派单队列、在每次任务完成后再分配一次。teammate 越多、任务越细，这个中央调度循环就越脆、越容易成为吞吐天花板。

Autonomous Agents 这套机制（`ottercode/team/board.py`）走的是另一条路——**自组织**：取消中央派单，把任务摆在一块所有人可见的"任务板"上，每个 teammate 干完活进入空闲时，自己去板上扫、自己认领、自己干。lead 只在两种时刻介入：建任务（拆目标、设依赖）和关机（发 shutdown 信号）。中间的派活环节被彻底去中心化。

这块"板"不是新的存储，而是 Task System 的一个**视图**：`scan_unclaimed_tasks` 用三重条件（pending + owner=None + can_start）从已有任务台账里筛出"当前可被认领"的子集。teammate 空闲时由 `idle_poll` 驱动一个轮询循环，每轮先查邮箱、再扫任务板：

- 查邮箱——若收到 `shutdown_request` 则回一个 `shutdown_response` 并关机；若有其他消息（lead 派的活、协作消息）则去干活；
- 查任务板——若有 unclaimed 任务则 `claim_task` 把自己名字写进 owner，去干活；
- 都没有——继续轮询，直到 `IDLE_TIMEOUT` 超时返回。

整条链路里没有一个"中央 dispatcher 在派单"，teammate 是从共享任务板**拉取**工作而非被**推送**工作。`scan_unclaimed_tasks` 同时被 `GET /tasks/unclaimed`（`ottercode/api/server.py:61-63`）暴露给 Web UI，所以这块板对人也可见——人能看，agent 也能看，是同一份共享状态。

## 二、核心数据结构

机制本身不引入新的持久化实体，全部定义在 `ottercode/team/board.py`，复用 Task System 的 `Task`（`ottercode/persistence/tasks.py:11-19`）和 `MessageBus`（`ottercode/team/mailbox.py:8`）。模块级只有两个调参常量：

```python
# ottercode/team/board.py:6-7
IDLE_POLL_INTERVAL = 5
IDLE_TIMEOUT = 60
```

- **`IDLE_POLL_INTERVAL = 5`**：轮询间隔，单位秒。teammate 空闲时每 5 秒醒一次去查邮箱 + 扫板。这个值是吞吐和开销的折中——太小则空转频繁（每次 `list_tasks` 都要 glob 整个 `.tasks/` 目录并逐个 `load_task`，`tasks.py:50-51`），太大则任务认领延迟高、shutdown 响应慢。5 秒是一个"人感知不到明显卡顿、又不会狂空转"的中间值。
- **`IDLE_TIMEOUT = 60`**：单次 idle 轮询的最长持续时间，单位秒。`idle_poll` 用 `deadline = time.time() + timeout`（`board.py:23`）给轮询画一条死线，超过就返回 `"timeout"`。这是"空闲 teammate 不会无限挂在一个轮询里"的限界——60 秒没等到活也没收到 shutdown，就让调用方决定下一步（继续 idle、还是退出）。

两个函数的签名：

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

`scan_unclaimed_tasks` 无参，返回一个 dict 列表，每个 dict 是任务的"认领摘要"——`id`（认领/执行主键）、`subject`/`description`（要干什么）、`worktree`（在哪个工作树里干，预留隔离）。注意它**不返回 `status`/`owner`/`blockedBy`**：因为能进这个列表的任务三态已经确定（一定是 pending、无 owner、依赖满足），返回冗余字段反而干扰调用方。它是 Task System 的一个**只读投影视图**，不改任何状态。

```python
# ottercode/team/board.py:19-22
def idle_poll(name: str, bus: MessageBus,
              interval: float = IDLE_POLL_INTERVAL,
              timeout: float = IDLE_TIMEOUT) -> str:
    """Poll for work. Returns 'work' (inbox or claimable task), 'shutdown', or 'timeout'."""
```

`idle_poll` 接收 teammate 的名字 `name`（用于读自己的邮箱、认领时写 owner）、共享的 `bus: MessageBus`，以及可选的 `interval`/`timeout`（默认取上面两个常量，留出测试时缩小窗口的口子）。返回值是三态字符串之一，`docstring` 明确写出了语义：`'work'`（邮箱有消息或成功认领了任务）、`'shutdown'`（收到关机请求）、`'timeout'`（轮询超时）。这三个返回值就是 teammate 生命周期的全部转移信号（见第四节）。

## 三、核心代码讲解

### 1. `scan_unclaimed_tasks`：三重过滤的可认领视图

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

它遍历 `list_tasks()`（glob `.tasks/*.json` 全量回读，`tasks.py:50-51`），用一个三重条件筛"可被认领"的任务，三个条件缺一不可，分属三个不同层面：

1. **`t.status == "pending"`**——状态机层面：任务还没被推进，既不是 `in_progress`（已被别人认领在做）也不是 `completed`（已做完）。这是 `claim_task` 能成功的前置（`tasks.py:66`）。
2. **`t.owner is None`**——协作层面：任务没被任何 agent 认领。注意它和上一条**不是**完全等价：理论上一个任务可能 `status=pending` 但 `owner` 已被写过又清掉（脏数据），或反之。两个条件同时判，是把"状态可推进"和"没被占"两件事都钉死。
3. **`can_start(t.id)`**——依赖图层面：任务的 `blockedBy` 依赖全部已完成（`tasks.py:54-61`）。这是拓扑序 gate，防止 teammate 抢跑前置未完成的任务。

三者合起来就是"拓扑序里当前可派发、且没人占"的任务集合——这就是任务板上"可领"的那一栏。返回的 dict 把 `worktree` 也带上（`board.py:15`），是为"一任务一工作树"的隔离模式留接口：teammate 认领后可据此切到独立 git worktree 再开工（`ottercode/team/worktree.py:84-88` 的 `bind_task_to_worktree` 写这个字段）。

### 2. `idle_poll`：deadline 限界的轮询循环

```python
# ottercode/team/board.py:23-26
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(interval)
        inbox = bus.read_inbox(name)
```

进入函数先算死线 `deadline`（当前时间 + timeout），整个轮询被框在 `while time.time() < deadline` 里——这是限界，保证无论板上有多少任务、claim 多少次失败，这个函数**最终一定会返回**，不会死循环。每轮先 `time.sleep(interval)`（注意是先睡再查，不是先查再睡——刚进入 idle 时先静默一个 interval，避免和上一轮工作紧贴着空转），然后 `bus.read_inbox(name)` 读自己的邮箱。

这里有个关键语义：`MessageBus.read_inbox` 是**破坏性读**——它读完会把邮箱文件 `unlink` 掉（`ottercode/team/mailbox.py:30`）。也就是说消息读一次就消费掉、不会重复处理。所以 `inbox` 拿到的就是"自上次读以来累积的全部新消息"，下轮再读就是空的（除非又有新消息写入）。

```python
# ottercode/team/board.py:27-35
        if inbox:
            for msg in inbox:
                if msg.get("type") == "shutdown_request":
                    bus.send(name, "lead", "Shutting down gracefully.",
                             "shutdown_response",
                             {"request_id": (msg.get("metadata") or {}).get("request_id", ""),
                              "approve": True})
                    return "shutdown"
            return "work"
```

邮箱优先于任务板（见第五节决策 1）。只要邮箱非空，这一轮就**不再扫任务板**，直接处理邮箱消息：遍历所有消息，若其中有任意一条 `type == "shutdown_request"`，立刻给 lead 回一个 `shutdown_response`（带上原请求的 `request_id` 和 `approve=True`），然后返回 `"shutdown"`。注意它**只发回复、不真的关进程**——`idle_poll` 只负责把"我同意关机"这个信号传回去，真正的进程退出由调用方（teammate 驱动循环）根据 `"shutdown"` 返回值执行。这是"协议层只管协议、控制层才管生命周期"的分层。

`(msg.get("metadata") or {}).get("request_id", "")` 这处写法值得注意（`board.py:32`）：`metadata` 可能是 `None`（`MessageBus.send` 只在传了 metadata 时才写这个键，`mailbox.py:20-21`），用 `or {}` 把 `None` 归一化成空 dict 再 `.get`，避免对 `None` 取属性抛 `AttributeError`。`request_id` 从原 `shutdown_request` 的 metadata 里原样取出回填——这是 shutdown 协议的关联 id（lead 发请求时生成，`ottercode/team/protocols.py:27,30`），让 lead 能把"这条同意关机的回复"对应回"我发出的哪一条关机请求"（`protocols.py:52-62` 的 `route_response` 按 request_id 匹配）。

如果邮箱里有消息但都不是 shutdown_request（比如 lead 派的活、其他 teammate 的协作消息），遍历完后落到 `return "work"`（`board.py:35`）——告诉调用方"有活干，去处理邮箱"。这种情况下**完全不扫任务板**：lead 主动派来的活优先级高于自己从板上领的活。

```python
# ottercode/team/board.py:36-40
        unclaimed = scan_unclaimed_tasks()
        if unclaimed:
            result = claim_task(unclaimed[0]["id"], name)
            if "Claimed" in result:
                return "work"
```

邮箱空才扫任务板。扫到可认领任务就 `claim_task(unclaimed[0]["id"], name)`——**只领第一个**（`unclaimed[0]`），不贪多。`claim_task` 内部会做两道检查（`tasks.py:66-69`）：状态必须是 `pending`、依赖必须满足，通过后置 `in_progress` + 写 `owner=name` 落盘，返回 `f"Claimed {task_id}"`（`tasks.py:73`）。`idle_poll` 用 `"Claimed" in result` 判断成功（`board.py:39`）——只有真正认领成功的返回串才含 `"Claimed"`，其他都是诊断信息（`not pending` / `blocked`）。认领成功返回 `"work"`，调用方据此去执行这个任务。

注意 claim 失败时（`result` 不含 `"Claimed"`）函数**既不返回也不 break**，而是落到 `while` 循环末尾、下一轮继续——这就是"claim 失败继续轮询"。失败最常见的原因是**竞态**：两个 teammate 同一轮都扫到同一个 pending 任务，A 先 claim 成功（status→in_progress），B 后 claim 时 `tasks.py:66` 的 `status != "pending"` 检查把它挡下，返回 `not pending`。B 不报错，下一轮再扫（此时该任务已不在 unclaimed 列表里，因为 owner 不是 None 了），去领别的或继续等。`while time.time() < deadline` 这条死线保证这个重试不会无限进行，最坏超时返回 `"timeout"`（见决策 2）。

```python
# ottercode/team/board.py:41
    return "timeout"
```

死线到了（`while` 条件不满足）还没等到活也没收到 shutdown，返回 `"timeout"`。调用方决定 timeout 后怎么办（继续轮询、还是退出 idle 进入别的状态），`idle_poll` 本身不替调用方做这个决策。

## 四、WORK/IDLE/SHUTDOWN 生命周期

`idle_poll` 的三个返回值（`'work'` / `'shutdown'` / `'timeout'`）编码了 teammate 的三态转移。teammate 驱动循环是 `idle_poll` 的消费侧：干完一个任务后调 `idle_poll` 进入 IDLE，根据返回值决定下一态。

- **WORK**：teammate 正在执行一个任务（认领来的或 lead 派的）。这个状态由调用方驱动——拿到 `idle_poll` 的 `"work"` 返回值后，执行任务（跑 agent loop 完成任务内容）、`complete_task` 收尾（`tasks.py:76-84`，还会报告新解锁的下游任务），然后回到 IDLE 等下一个活。
- **IDLE**：teammate 干完活、暂无任务，进入 `idle_poll` 轮询。每 5 秒查一次邮箱 + 任务板，在 WORK / SHUTDOWN / timeout 三种出口之间等待。
- **SHUTDOWN**：收到 lead 的 `shutdown_request`，`idle_poll` 回复 `shutdown_response` 后返回 `"shutdown"`。调用方据此优雅退出（不再认领新任务、收尾当前资源）。这是受控关机——lead 主动发起、teammate 确认，不是 kill。

转移图：

```
        complete_task                    idle_poll='work'(认领/邮箱)
   WORK ──────────────► IDLE ──────────────────────────► WORK
   ▲                     │
   │                     ├── idle_poll='shutdown' ──► SHUTDOWN (退出)
   │                     └── idle_poll='timeout'  ──► (调用方决策: 续轮询/退出)
   └─ (lead 派活/重新认领)
```

自组织的核心在这条链路里体现得最清楚：**IDLE → WORK 的转移不需要 lead 介入**。teammate 自己扫板、自己 claim、自己进 WORK。lead 只负责 WORK → SHUTDOWN 这条关机边（通过 `shutdown_request`），以及上游建任务、设依赖。中间的派活环节被去掉了。多个 teammate 并发 idle 时，各自独立轮询同一块板，靠 `claim_task` 的 owner 检查串行化认领——谁先 claim 成功谁干，后到的领别的或继续等，无需中央仲裁。

> 说明：`board.py` 实现的是这套机制的**原语层**——`scan_unclaimed_tasks`（板的视图）和 `idle_poll`（轮询 + 三态返回值）。teammate 驱动循环（WORK 态执行任务、调 `complete_task`、根据返回值转移）是消费侧，本仓库当前未把 `idle_poll` 接进一个具体的 runner（`idle_poll` 没有调用方）。换言之，三态转移的**信号协议**已就位（三个返回值 + shutdown 回复约定），驱动循环是按这套协议编写的消费方。面试时把这个分层讲清楚——原语已实现、runner 是消费侧——比假装有一个完整的 teammate.py 更准确。

## 五、关键设计决策

### 1. 邮箱优先于任务板

`idle_poll` 每轮**先查邮箱、邮箱空才扫任务板**（`board.py:26` 在 `board.py:36` 之前）。这个顺序不是随意的，有三层理由：

- **shutdown 是最高优先级信号**。`shutdown_request` 走邮箱，若先扫板、板上正好有可领任务，teammate 会先去 claim + 干活，把关机信号往后延。把邮箱放前面，保证 shutdown 的响应延迟被 `IDLE_POLL_INTERVAL`（5 秒）封顶——最多睡一个 interval 就能处理到关机请求，不会被一个新认领的任务拖住。
- **lead 派的活比自领的活更定向**。邮箱里的非 shutdown 消息往往是 lead 针对这个 teammate 具体派的活或协作指令，带上下文；任务板上的活是"谁都能领"的公共池。定向指令优先于公共池，符合"领导意图优先于自治"的协作直觉。
- **避免无谓扫板**。`scan_unclaimed_tasks` 要 glob 全部任务文件 + 逐个 `load_task` + 对每个依赖再 `load_task`（`can_start`，`tasks.py:55-60`），开销不低。邮箱有消息时跳过这步，是性能上的小优化。

### 2. claim 失败继续轮询，deadline 限界防死循环

`claim_task` 返回非 `"Claimed"`（认领失败）时，`idle_poll` 既不返回也不 break，落到 `while` 末尾下一轮继续（`board.py:39-40` 没有 else 分支）。失败的主要原因是并发竞态——另一个 teammate 抢先认领了同一个任务（`tasks.py:66` 的 `status != "pending"` 挡下后来者）。这种"被人抢先"是正常的协作现象，不该让 teammate 报错退出，而该去领别的或等新的。

但"继续轮询"必须有上限，否则板上一直无可领任务、又一直 claim 不到，会变成死循环。`while time.time() < deadline`（`board.py:24`）就是这个限界——`deadline = time.time() + timeout`（`board.py:23`，默认 60 秒）。无论 claim 成功与否、板上有无任务，时间一到就跳出返回 `"timeout"`（`board.py:41`）。这是"用时间限界换活性"的典型手法：不引入额外的"重试计数器"或"任务版本号"，单纯用墙钟时间给轮询画边界，简单且足够。

### 3. `claim_task` 的 owner 检查防重复认领（串行场景）

两个 teammate 同时 idle、扫到同一个 pending 任务，靠 `claim_task` 内部的状态检查串行化：A 先 claim，`status` 置 `in_progress`、`owner=A` 落盘（`tasks.py:70-72`）；B 后 claim，`load_task` 读到的已是 `in_progress`，`if task.status != "pending"`（`tasks.py:66`）命中，返回 `not pending` 错误串，B 的 `idle_poll` 因 `"Claimed" not in result` 不返回、继续轮询。这样在**串行**场景下，owner 检查保证一个任务不会被两个 teammate 同时认领。

> **并发场景的局限**：`claim_task` 是 load → check → save 三步、**非原子**，存在 TOCTOU 窗口——A 和 B 几乎同时 load 到 `pending`、都通过检查、都 save 各自的 owner，最后一次写覆盖前一次，两个 teammate 都收到 `"Claimed"` 返回串、都以为自己领到了。`status != "pending"` 只挡得住串行的先后认领，挡不住并发的读改写交错。当前缓解靠 5 秒轮询间隔 + teammate 数量少、碰撞窗口小；根治需要文件锁（`fcntl.flock`）或原子 CAS（临时文件 + `os.replace`）。这是已知技术债，机制 s12 的文档（`docs/modules/12-task-system.md` Q5）有详细讨论，此处不展开。

### 4. shutdown 请求带 `request_id` 回复

lead 发关机请求时生成一个 `request_id`（`protocols.py:27`），嵌进 `shutdown_request` 的 metadata（`protocols.py:30`）。teammate 的 `idle_poll` 收到后，把同一个 `request_id` 原样回填进 `shutdown_response` 的 metadata，并附 `approve=True`（`board.py:32-33`）。lead 侧的 `route_response` 按 `request_id` 把回复匹配回原请求、置状态为 approved（`protocols.py:52-62`）。

这套关联 id 模式解决的是"多对多关机的对应问题"：lead 可能同时给多个 teammate 发 shutdown，或对同一个 teammate 重发；没有 request_id，lead 收到一条 `shutdown_response` 不知道是回应哪条请求、哪个 teammate。有了 request_id，每条请求-回复可追溯，lead 能精确知道"谁已经同意关机、哪条请求还挂着"。这是分布式协议里 request/correlation id 的标准用法，让关机过程从"广播 + 祈祷"变成"可跟踪的请求-回复"。

### 5. 任务板是 Task System 的只读视图，不另起存储

`scan_unclaimed_tasks` 不维护独立的"任务板"数据结构，而是每次实时从 `.tasks/*.json` 现筛（`board.py:12` 调 `list_tasks`）。这意味着任务板**永远和任务台账一致**——lead 新建一个任务（`create_task` 落盘）、或某个 teammate 完成一个任务解锁了下游（`complete_task` 报告 unblocked），下一轮 `scan_unclaimed_tasks` 立刻看得见，无需任何同步/通知机制。代价是每次扫板都要 glob + 逐个 load，但任务量级小（一个工作目录几十个），开销可接受。这是"无冗余存储、查询时计算"的取舍：用查询开销换掉了"维护一份板副本 + 保持一致"的复杂度。

## 六、面试可能问到的问题

**Q1：自治任务板和中央 dispatcher 分配有什么区别？为什么要自组织？**

中央 dispatcher 模式里，lead 是派单单点：它要跟踪每个 teammate 的忙闲、维护派单队列、每次任务完成后再分配一次。teammate 多了、任务细了，这个调度循环就成了吞吐瓶颈和单点故障——lead 一卡住，所有人都没活干。自治任务板（`board.py`）把"派活"这件事去中心化：任务摆在一块所有人可见的板上（`scan_unclaimed_tasks` 是 Task System 的只读视图，`board.py:10-16`），teammate 干完活进 `idle_poll` 自己扫板、自己 `claim_task`、自己干，不需要 lead 逐个推送。lead 只在两端介入——建任务（拆目标设依赖）和关机（发 `shutdown_request`）。好处是吞吐随 teammate 数线性扩展（N 个 teammate 并发领活，互不阻塞）、lead 退化为协调者而非瓶颈；代价是并发认领需要靠 `claim_task` 的 owner 检查串行化（见 Q5），且没有全局最优分配（谁先扫到谁领，不保证负载均衡）。对"任务大致独立、顺序不敏感"的场景，自治的简单性远胜中央调度的精确性。

**Q2：`idle_poll` 的三种返回值分别代表什么？调用方该怎么处理？**

`idle_poll` 返回三态字符串（`board.py:22` docstring）：`'work'`、`'shutdown'`、`'timeout'`。`'work'` 有两种来源——邮箱有消息（lead 派活或协作消息，`board.py:35`）或成功认领了任务板上的任务（`board.py:40`），调用方据此进 WORK 态：处理邮箱消息或执行认领的任务、`complete_task` 收尾，然后回 IDLE。`'shutdown'` 表示收到 lead 的 `shutdown_request`、已回复 `shutdown_response`（`board.py:30-34`），调用方应优雅退出——不再认领新任务、释放资源、结束进程。`'timeout'` 表示轮询到 `IDLE_TIMEOUT`（60 秒）既没活也没 shutdown（`board.py:41`），调用方自主决策：继续 idle（再调一次 `idle_poll`）、还是退出 idle 转入别的状态。关键点是 `idle_poll` 只产出转移信号、不执行转移动作——真正的工作执行、进程退出都由调用方（teammate 驱动循环）根据返回值做，这是协议层和控制层的分层。

**Q3：为什么邮箱优先于任务板？把 shutdown 放任务板上不行吗？**

`idle_poll` 每轮先 `read_inbox`、邮箱空才 `scan_unclaimed_tasks`（`board.py:26` 先于 `board.py:36`）。三层理由：一是 shutdown 是最高优先级控制信号，走邮箱能保证响应延迟被 5 秒 interval 封顶——若先扫板、板上正好有可领任务，teammate 会先 claim 干活把关机拖住；二是 lead 派来的邮箱消息比公共任务板上的活更定向、带上下文，定向指令优先于自治领活符合协作直觉；三是邮箱有消息时跳过扫板，省掉 glob + 逐个 load 的开销。把 shutdown 放任务板上不行——任务板是"可领任务"的视图（`scan_unclaimed_tasks` 筛的是 pending+无owner+可启动的 Task），shutdown 不是任务、不该进 `.tasks/`，而且板上任务会被认领消费，shutdown 信号不该被"认领"语义污染。邮箱天然适合点对点的控制信令（lead→特定 teammate），任务板适合广播式的工作池，两者职责正交。

**Q4：claim 失败了 `idle_poll` 怎么办？会不会死循环？**

不会死循环。`claim_task` 失败（返回串不含 `"Claimed"`，`board.py:39`）时，`idle_poll` 既不返回也不 break，落到 `while` 循环末尾、下一轮继续扫板。失败最常见原因是并发竞态——另一个 teammate 抢先认领了同一任务，`tasks.py:66` 的 `status != "pending"` 挡下后来者返回 `not pending`。这种"被人抢先"是正常协作现象，不该让 teammate 报错退出。防死循环靠的是 `while time.time() < deadline`（`board.py:24`），`deadline = time.time() + timeout`（默认 60 秒，`board.py:23`）——无论 claim 成功与否、板上有无任务，墙钟一到就跳出返回 `"timeout"`（`board.py:41`）。这是"用时间限界换活性"：不引入重试计数器或任务版本号，单纯用墙钟画边界，简单且足够。下一轮扫板时那个被抢走的任务已不在 unclaimed 列表（owner 非 None），teammate 自然会去领别的或继续等。

**Q5：怎么防止两个 teammate 认领同一个任务？真的防得住吗？**

`claim_task` 的 `if task.status != "pending"`（`tasks.py:66`）是防重复认领的应用层检查：A 先 claim 把 status 置 `in_progress` 落盘，B 后 claim 时 load 到的已是 `in_progress`，被挡下返回 `not pending`，B 的 `idle_poll` 因 `"Claimed" not in result` 不返回、继续轮询。这在**串行**场景下有效——先后两次 claim 之间有一次落盘可见。但**并发**场景防不住：`claim_task` 是 load → check → save 三步、非原子，A 和 B 几乎同时 load 到 `pending`、都通过检查、都 save 各自 owner，存在 TOCTOU 窗口，最后一次写覆盖前一次，两个 teammate 都收到 `"Claimed"`、都以为领到了。当前缓解靠 5 秒轮询间隔（`IDLE_POLL_INTERVAL=5`，`board.py:6`）+ teammate 数量少，碰撞窗口小、概率低。根治要加文件锁（`fcntl.flock`）或原子 CAS（写临时文件再 `os.replace`，写前重读校验）。这是已知技术债，面试诚实指出局限比粉饰更得分——机制 s12 文档（`docs/modules/12-task-system.md` Q5）有详细讨论。

**Q6：shutdown 是怎么从 lead 传播到 teammate 的？为什么要有 request_id？**

两段式请求-回复。lead 调 `ProtocolManager.request_shutdown(teammate)`（`protocols.py:26-31`），生成 `request_id`（`protocols.py:27`）、把 `shutdown_request` 消息发到 teammate 邮箱、metadata 带 `{"request_id": req_id}`（`protocols.py:29-30`）。teammate 的 `idle_poll` 下一轮 `read_inbox` 收到（最多延迟一个 `IDLE_POLL_INTERVAL`=5 秒），识别 `type == "shutdown_request"`，给 lead 回 `shutdown_response`、metadata 回填同一个 `request_id` + `approve=True`（`board.py:30-33`），然后返回 `"shutdown"`。lead 侧 `route_response` 按 `request_id` 把回复匹配回原请求、置状态 approved（`protocols.py:52-62`）。teammate 驱动循环拿到 `"shutdown"` 返回值后真正优雅退出。`request_id` 解决的是多对多关机的对应问题：lead 可能同时给多个 teammate 发 shutdown、或对同一 teammate 重发，没有 request_id 就不知道一条回复回应的是哪条请求、哪个 teammate。有了它，每条请求-回复可追溯，关机从"广播+祈祷"变成"可跟踪的协议"。注意 `idle_poll` 只发回复、不执行退出——进程退出是调用方的职责，协议层只管协议。

**Q7：`idle_poll` 返回 `"timeout"` 之后 teammate 怎么办？一直空转吗？**

`"timeout"`（`board.py:41`）只表示"这次 60 秒的轮询没等到活也没收到 shutdown"，它不是错误也不是终态——`idle_poll` 把"接下来怎么办"的决定权交回调用方。常见的消费侧策略有三种：一是立刻再调一次 `idle_poll` 继续等（适合"teammate 常驻、随时待命"的部署，相当于把单次 60 秒轮询串成无限待命）；二是退出 idle、转入低频休眠或退出进程（适合"按需拉起"的部署，没活就释放资源）；三是回 lead 报告空闲、由 lead 决定派活还是关机（半自治回退）。选哪种取决于部署形态，`idle_poll` 本身不替你选——它只保证"单次轮询有界、三态返回清晰"，策略由消费侧组合。这和 Q2 的分层是一致的：协议层产信号，控制层做决策。值得强调的是，无论选哪种，都不会"一直空转"——每轮有 5 秒 sleep（`board.py:25`）、每 60 秒必有一次返回，CPU 占用被 sleep 压住，不是忙等。

**Q8：自治任务板和 Task System（机制 s12）怎么协作？边界在哪？**

两者是"数据层 + 视图层/调度层"的关系，边界清晰。Task System（`ottercode/persistence/tasks.py`）提供数据原语：`Task` 实体落盘、`blockedBy` 依赖图、`can_start` 拓扑序 gate、`claim_task`/`complete_task` 状态机、`complete_task` 完成时报告新解锁任务（`tasks.py:76-84`）。自治任务板（`ottercode/team/board.py`）在这之上做两件事：一是 `scan_unclaimed_tasks` 用 `pending + owner is None + can_start` 三重条件把 Task System 投影成"可领视图"（`board.py:10-16`），不改任何状态、纯只读；二是 `idle_poll` 编排"查邮箱 → 扫视图 → 认领"的轮询循环，调 `claim_task` 推进状态机（`board.py:38`）。两者通过三个原语解耦：`list_tasks`/`can_start`（读侧）、`claim_task`（写侧）。Task System 不知道有任务板，任务板不重复实现任务存储。协作链路是闭环的：teammate 认领任务 → 执行 → `complete_task` 报告 unblocked → 下游任务翻成 `can_start=True` → 下一个 idle teammate 下一轮 `scan_unclaimed_tasks` 扫到 → 认领 → 接力。整张依赖图被多个 teammate 沿拓扑序自治消解，无需中央调度。`scan_unclaimed_tasks` 还被 `GET /tasks/unclaimed`（`server.py:61-63`）暴露给 Web UI，所以人看和 agent 看是同一份板——这也是"共享状态"的体现。
