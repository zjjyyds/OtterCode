# 14 · Cron Scheduler —— 定时触发

> 一句话定位：按 cron 表达式定时触发任务，不需要人推。守护线程 + cron_queue + pre_turn 注入。

## 一、整体架构定位

Cron Scheduler 解决的核心问题是"需要定时执行"——比如每隔几分钟巡检一次工作区、每天某个时点跑一次总结、或一次性延时提醒。这类需求的共性是触发源是**时间**，而不是用户输入或工具结果，传统的"用户发消息→agent 响应"循环无法表达。

OtterCode 的做法是把"定时"和"执行"解耦成三段：

1. **守护线程按分钟匹配 cron**：一个 daemon 线程每秒醒来，取当前时间，遍历所有已注册的 `CronJob`，用 `cron_matches` 判断 cron 表达式是否命中当前分钟。
2. **命中的任务写 cron_queue**：命中且本分钟未触发过的任务，被追加进一个 `cron_queue` 列表，并不立即执行。
3. **agent pre_turn 消费注入**：`make_pre_turn` 返回的钩子挂到 `AgentLoop`，在每轮 LLM 调用前 drain 队列，把每个到期任务的 prompt 包成一条 `[Scheduled] ...` 的 user 消息塞进对话。

关键点在于 agent **自调度**：scheduler 本身不调用 LLM、不跑工具，它只负责"到点了往队列里塞任务"；真正执行交给 agent 主循环在下一轮 pre_turn 时取走。这样定时触发天然复用了 agent 的并发模型（单线程串行 turn），不需要在守护线程里碰 client/registry，规避了线程安全问题。

## 二、核心数据结构

### 2.1 CronJob

一个定时任务的全部描述就是一个 dataclass（`ottercode/persistence/cron.py:10-16`）：

```python
@dataclass
class CronJob:
    id: str
    cron: str
    prompt: str
    recurring: bool = True
    durable: bool = True
```

- `id`：调度器内部 key，由 `schedule` 用 `f"cron_{random.randint(0, 99999999):08d}"` 生成 8 位零填充随机串（`cron.py:58`）。
- `cron`：标准 5 字段 cron 表达式（`minute hour dom month dow`）。
- `prompt`：触发时要注入给 agent 的提示文本。
- `recurring`：是否循环。`True` 每次命中都触发；`False` 只触发一次，触发后从 `scheduled_jobs` 删除（`cron.py:105-106`）。
- `durable`：持久化开关。该字段贯穿 `schedule`（`cron.py:57,59`）与 `cron_specs` 的工具 schema（`cron.py:122,124-125`），但 `cron.py` 内部**并未消费它做落盘**——是为后续磁盘持久化预留的开关，当前实现里所有任务都在内存。

### 2.2 CronScheduler

调度器状态（`cron.py:47-54`）：

```python
class CronScheduler:
    def __init__(self):
        self.scheduled_jobs: dict[str, CronJob] = {}   # 已注册任务表
        self.cron_queue: list[CronJob] = []            # 已触发待注入队列
        self._lock = threading.Lock()                  # 保护上面两个结构
        self._last_fired: dict[str, str] = {}          # job_id -> "YYYY-MM-DD HH:MM" 分钟标记
        self._running = False                          # 守护线程运行标志
        self._thread = None                            # 守护线程句柄
```

`scheduled_jobs` 是注册表，`cron_queue` 是触发缓冲，两者都被 `_lock` 保护。`_last_fired` 是分钟级去重的核心：记录每个 job 上次触发的分钟标记，确保同一分钟内即便 `_loop` 多次醒来也只触发一次。

### 2.3 cron 表达式

5 字段（`cron.py:20-23`）：`minute hour dom month dow`，分别对应 `dt.minute, dt.hour, dt.day, dt.month, dt.weekday()`（`cron.py:24`）。`dow`（day of week）需要单独转换，见第三节。

## 三、核心代码讲解

### 3.1 cron_matches —— 表达式匹配

`cron_matches(cron_expr, dt)` 判断给定时刻 `dt` 是否命中表达式（`cron.py:19-44`）。先把表达式按空格切成 5 段，段数不为 5 直接返回 `False`（`cron.py:20-22`）：

```python
parts = cron_expr.split()
if len(parts) != 5:
    return False
minute, hour, dom, month, dow = parts
```

核心是内层 `match(field, value)` 函数（`cron.py:26-38`），支持三种语法：

```python
def match(field, value):
    if field == "*":                       # 通配，任意值都命中
        return True
    if field.startswith("*/"):             # 步进 */n
        try:
            step = int(field[2:])
            return step > 0 and (value % step) == 0
        except ValueError:
            return False
    try:
        return int(field) == value         # 精确匹配
    except ValueError:
        return False
```

- `*`（`cron.py:27-28`）：通配，永远命中。
- `*/n`（`cron.py:29-34`）：步进，`value % n == 0` 即命中。`*/15` 在 minute 字段就是每 15 分钟（0、15、30、45）。`step > 0` 防止 `*/0` 触发除零。
- 精确整数（`cron.py:35-38`）：`int(field) == value`，解析失败返回 `False`。

注意这里**不支持**列表（`1,5,10`）、范围（`1-5`）、`*/n` 以外的步进写法（如 `5-30/2`），是一个刻意简化的子集——覆盖最常见的"每 N 分钟/每天某点/每月某号"场景，复杂表达式会被 `match` 当作精确匹配解析失败而静默不命中。

### 3.2 dow 转换 —— 为什么不能直接用 weekday()

这是 cron 模块最容易被忽视的坑（`cron.py:40-44`）：

```python
# dow in cron is 0-6 (Sunday=0); datetime.weekday() is 0-6 (Monday=0)
cron_dow = (dt.weekday() + 1) % 7
return (match(minute, dt.minute) and match(hour, dt.hour)
        and match(dom, dt.day) and match(month, dt.month)
        and match(dow, cron_dow))
```

两套编号体系不一致：

- 标准 cron 的 `dow`：`0=Sunday, 1=Monday, ..., 6=Saturday`（周日是 0）。
- Python `datetime.weekday()`：`0=Monday, 1=Tuesday, ..., 6=Sunday`（周一是 0）。

如果直接把 `dt.weekday()` 喂给 `match(dow, ...)`，写 `0` 本意是"周日"，却会匹配到 `weekday()==0` 的周一——错位一整天。修正用 `(dt.weekday() + 1) % 7`：周一 `0→1`、…、周六 `5→6`、周日 `6→0`，正好对齐 cron 的 `Sunday=0`。前四个字段（minute/hour/dom/month）两套体系一致，无需转换，所以只有 dow 走 `cron_dow`。

### 3.3 CronScheduler._loop —— 守护线程主循环

`_loop` 是 daemon 线程的执行体（`cron.py:95-106`）：

```python
def _loop(self):
    while self._running:
        time.sleep(1)
        now = datetime.now()
        marker = now.strftime("%Y-%m-%d %H:%M")
        with self._lock:
            for job in list(self.scheduled_jobs.values()):
                if cron_matches(job.cron, now) and self._last_fired.get(job.id) != marker:
                    self.cron_queue.append(job)
                    self._last_fired[job.id] = marker
                    if not job.recurring:
                        del self.scheduled_jobs[job.id]
```

逐行拆解：

- `time.sleep(1)`（`cron.py:97`）：每秒醒一次。cron 精度是分钟，1 秒轮询保证分钟切换后被尽快发现，最坏延迟 < 1 秒。
- `marker = now.strftime("%Y-%m-%d %H:%M")`（`cron.py:99`）：把当前时间压成"分钟级"字符串。秒被丢掉，所以同一分钟内 marker 恒定。
- `for job in list(self.scheduled_jobs.values())`（`cron.py:101`）：**快照迭代**。因为循环体内可能 `del self.scheduled_jobs[job.id]`，直接迭代 dict 视图会触发 `RuntimeError: dictionary changed size during iteration`。`list(...)` 先复制一份引用再遍历，删除原 dict 不影响迭代。
- `cron_matches(...) and self._last_fired.get(job.id) != marker`（`cron.py:102`）：双重条件。表达式命中**且**本分钟没触发过。`_last_fired` 记录上次触发的 marker，相等则跳过——这是防同分钟重复触发的关键（守护线程每秒醒，一分钟会醒 60 次，若不挡会触发 60 次）。
- `self.cron_queue.append(job)` + `self._last_fired[job.id] = marker`（`cron.py:103-104`）：入队并更新标记。
- `if not job.recurring: del ...`（`cron.py:105-106`）：一次性任务触发后立即从注册表删除，下一分钟自然不再匹配。

注意整个匹配+入队+删除都在 `with self._lock` 内（`cron.py:100`），与 `consume`/`list_jobs`/`cancel` 互斥。

### 3.4 consume / list_jobs / cancel —— 持锁的读端

```python
def consume(self) -> list:                 # cron.py:79-83
    with self._lock:
        out = list(self.cron_queue)
        self.cron_queue.clear()
        return out
```

`consume` 是"取出并清空"：在锁内复制一份 `cron_queue` 再 `clear()`，返回副本。这保证 pre_turn 拿到的列表是某一时刻的快照，且 drain 操作原子。

```python
def list_jobs(self) -> list:               # cron.py:71-73
    with self._lock:
        return list(self.scheduled_jobs.values())
```

`list_jobs` 同样返回 `list(...)` 快照，而非 live 视图。这不是多余的——这是审查阶段修复的 race：`list_crons` 工具（`cron.py:128-129`）会 `"\n".join(... for j in scheduler.list_jobs())` 遍历返回值，而 `_loop` 线程可能并发 `del self.scheduled_jobs[job.id]`（`cron.py:106`）。若 `list_jobs` 返回的是 `self.scheduled_jobs.values()` 的 live 视图，join 的遍历期间 dict 被另一线程删除，就会抛 `dictionary changed size during iteration`。`list(...)` 在锁内冻结一份引用，遍历与删除彻底解耦。（详见第六节 Q4。）

```python
def cancel(self, job_id: str) -> str:      # cron.py:64-69
    with self._lock:
        if job_id in self.scheduled_jobs:
            del self.scheduled_jobs[job_id]
            return f"Cancelled {job_id}"
        return f"Unknown job {job_id}"
```

`cancel` 在锁内删 job。注意它不清理 `_last_fired`，也不动 `cron_queue`——如果一个 job 已入队但还没被 consume，cancel 后它仍会被注入一次。这是有意的小妥协：避免 cancel 还要去队列里线性查找，代价是至多多注入一条已取消任务的 prompt（agent 看到后自行忽略即可）。

### 3.5 make_pre_turn —— 注入钩子

```python
def make_pre_turn(self):                   # cron.py:108-112
    def pre_turn(messages):
        for job in self.consume():
            messages.append({"role": "user", "content": f"[Scheduled] {job.prompt}"})
    return pre_turn
```

返回一个闭包，捕获 `self`。被 `AgentLoop` 在每轮 LLM 调用前调用（`ottercode/core/loop.py:35-39`）：drain 队列，把每个到期 job 的 prompt 包成 `[Scheduled] ...` 的 **user 消息**追加到 `messages` 末尾。

用 user role 而非 system role 是有意的：定时任务要驱动 agent 采取行动（"去巡检""去总结"），user 角色更接近"有人在催"，能触发 agent 的行动倾向；system 角色更像背景设定。`[Scheduled]` 前缀则让模型知道这不是真人发的，而是定时器触发，便于它在回复里区分来源。

### 3.6 cron_specs —— 暴露给模型的三个工具

`cron_specs(scheduler)` 把调度器包装成三个 `ToolSpec`（`cron.py:115-134`）：

```python
ToolSpec("schedule_cron", "...", {...},
         lambda cron, prompt, recurring=True, durable=True:
             ToolResult(scheduler.schedule(cron, prompt, recurring, durable).id)),   # cron.py:117-125
ToolSpec("list_crons", "...", {...},
         lambda: ToolResult("\n".join(f"{j.id} {j.cron} {j.prompt}"
                                      for j in scheduler.list_jobs()) or "(none)")),   # cron.py:126-129
ToolSpec("cancel_cron", "...", {...},
         lambda job_id: ToolResult(scheduler.cancel(job_id))),                        # cron.py:130-133
```

- `schedule_cron`：必填 `cron`/`prompt`，可选 `recurring`/`durable`，返回新 job 的 `id`。
- `list_crons`：列出所有 job 的 `id cron prompt`，空时返回 `(none)`。它的遍历依赖 `list_jobs` 的快照安全性。
- `cancel_cron`：按 `job_id` 取消。

三个工具的执行体都是闭包，捕获启动期创建的 `scheduler` 实例，模型像调普通工具一样调度定时任务。

## 四、守护线程与触发去重

### 4.1 daemon 线程

`start` 启动守护线程（`cron.py:85-90`）：

```python
def start(self) -> None:
    if self._running:
        return
    self._running = True
    self._thread = threading.Thread(target=self._loop, daemon=True)
    self._thread.start()
```

- **幂等**（`cron.py:86-87`）：`if self._running: return`，重复调用 `start` 不会起多个线程。
- **daemon=True**（`cron.py:89`）：标记为守护线程，主进程退出时自动被杀，不需要显式 join。这对 CLI 工具很重要——agent 跑完退出时 `_loop` 不会卡住进程。

`stop` 只置标志位（`cron.py:92-93`）：`self._running = False`。线程在下次 `while self._running` 检查时退出（最多再 sleep 1 秒）。它**不 join**、不强制中断——靠 `_running` 标志的协作式停止。

### 4.2 分钟级去重

`_last_fired` 用 `"YYYY-MM-DD HH:MM"` 分钟标记确保每分钟只触发一次（`cron.py:99,102,104`）。机制是：

- 守护线程每秒醒，一分钟内 `cron_matches` 会对同一个 job 返回 60 次 `True`。
- 第一次命中时 `_last_fired.get(job.id) != marker` 成立，入队并把 `_last_fired[job.id]` 设为当前 marker。
- 之后 59 次 `marker` 不变，`!= marker` 不成立，跳过。
- 分钟切换后 marker 变化，条件重新成立，下一分钟第一次命中时再触发。

如果不做这层去重，`*/1`（每分钟）的表达式实际会每秒触发一次，队列瞬间爆炸。这是整个模块正确性的关键支点。

### 4.3 非循环任务的自清理

`recurring=False` 的任务在触发后直接从 `scheduled_jobs` 删除（`cron.py:105-106`），不需要单独的"已完成"清理逻辑。删除发生在锁内，与 `cancel`/`list_jobs` 互斥。这就是 one-shot 定时的实现：schedule 一次 → 到点触发一次 → 自动消失。

## 五、关键设计决策

1. **5 字段 cron 子集，刻意不支持列表/范围**。`match` 只认 `*`、`*/n`、精确整数（`cron.py:26-38`）。这放弃了 `1,5,10`、`1-5`、`5-30/2` 等高级语法，换来实现极简（不到 20 行）和零外部依赖。覆盖"每 N 分钟/每天 N 点/每月 N 号/每周 N"这几类主流场景已足够；复杂调度可由模型组合多个 job 表达。代价是写 `1,15,30` 会被静默当精确匹配解析失败而不命中——属于有意的取舍。

2. **分钟级去重而非秒级精度**。`_last_fired` 用分钟 marker（`cron.py:99`），cron 精度本身就是分钟。1 秒轮询只是为了"分钟切换后尽快发现"，不是为了秒级触发。把精度卡死在分钟，避免了对 `time.sleep` 抖动、系统时钟跳变的敏感，也把单 job 每分钟最多一条注入写成不变式。

3. **daemon 线程 + 标志位停止**。`daemon=True`（`cron.py:89`）让进程退出时线程自动消亡，`stop` 只置 `_running=False`（`cron.py:93`）协作式退出，不 join 不强杀。简单可靠，代价是 `stop` 后线程最多还活 1 秒（`sleep` 中），对 CLI 场景完全可接受。

4. **list_jobs 持锁快照（审查修复的 race）**。`list_jobs` 返回 `list(self.scheduled_jobs.values())` 而非 live 视图（`cron.py:71-73`），且整个拷贝在 `_lock` 内。这是为修复 `list_crons` 遍历期间 `_loop` 并发删除导致的 `dictionary changed size during iteration`。同理 `_loop` 自身迭代也用 `list(...)` 快照（`cron.py:101`），因为循环体内要 `del`。两个读/写点都靠快照+锁解耦。

5. **cron_queue 队列解耦触发与执行**。守护线程只入队（`cron.py:103`），不调 LLM、不跑工具；执行交给 pre_turn 在 agent 主线程 drain（`cron.py:110`）。这样定时触发复用了 agent 单线程串行 turn 的并发模型，client/registry 完全不被守护线程触碰，从结构上消除了"在后台线程里调 LLM"的线程安全雷区。

6. **build_agent 启动 sched.start() 的副作用**。`cli/app.py:88-95` 的 `enable_cron` 分支做了四件事：实例化 `CronScheduler`、存进 `state["cron"]`、注册三个 cron 工具、`pre_turns.insert(0, sched.make_pre_turn())` 注入钩子、最后 `sched.start()` 拉起守护线程。注意 `start()` 是构造期的副作用——`build_agent` 返回后线程已在后台跑，而 `make_pre_turn` 的闭包通过 `pre_turns` 列表（`cli/app.py:115-117` 组合成总 pre_turn）挂在 `AgentLoop` 上。线程与钩子共享同一个 `sched` 实例，靠 `_lock` 通信。

7. **durable 字段预留未消费**。`durable` 贯穿 `CronJob`/`schedule`/工具 schema（`cron.py:16,57,59,122,124-125`），但 `cron.py` 内无任何落盘逻辑——所有任务随进程退出消失。这是显式预留：未来加 `tasks.py` 那样的磁盘持久化时，`durable=True` 的 job 需要序列化到文件、重启后重建。当前默认 `True` 是 API 契约先行，实现后补。

## 六、面试可能问到的问题

**Q1：cron 表达式是怎么解析的？支持哪些语法？**

A：`cron_matches`（`cron.py:19-44`）按空格切 5 段，段数不为 5 直接 `False`。每段交给内层 `match(field, value)`（`cron.py:26-38`）判断，支持三种：`*` 通配永远命中；`*/n` 步进——`value % n == 0` 且 `n>0` 即命中；精确整数——`int(field) == value`，解析失败返回 `False`。5 个字段全部命中才返回 `True`（`cron.py:42-44`）。**不支持**列表 `1,5`、范围 `1-5`、混合步进 `5-30/2`——这些会被当精确匹配解析失败而静默不命中。这是有意的子集：用不到 20 行覆盖"每 N 分钟/每天 N 点/每月 N 号/每周 N"等主流场景，复杂需求靠组合多个 job。

**Q2：dow 为什么要做 `(weekday()+1) % 7` 转换，不转会怎样？**

A：因为 cron 和 Python `datetime` 对周几的编号起点不同。cron 的 `dow` 是 `0=Sunday, 1=Monday, ..., 6=Saturday`，周日为 0；而 `datetime.weekday()` 是 `0=Monday, ..., 6=Sunday`，周一为 0（`cron.py:40` 注释明确写了这点）。不转换的话，写 `0` 本意"周日"，却会匹配 `weekday()==0` 的周一——整整错一天。`(dt.weekday()+1) % 7` 把周一 `0→1`、…、周六 `5→6`、周日 `6→0`，对齐 cron 的 `Sunday=0`（`cron.py:41`）。前四个字段（minute/hour/dom/month）两套体系一致，无需转换，所以只 dow 走 `cron_dow`。这是 cron 实现里最经典的隐蔽 bug，不转就是"周日定时周一才响"。

**Q3：守护线程每秒醒一次，为什么同一个任务一分钟内不会触发 60 次？**

A：靠 `_last_fired` 的分钟级 marker 去重（`cron.py:99,102,104`）。`_loop` 每秒醒来取 `now`，把 `now` 压成 `"%Y-%m-%d %H:%M"` 字符串——秒被丢掉，所以同一分钟内 marker 恒定。匹配条件是 `cron_matches(...) and self._last_fired.get(job.id) != marker`：本分钟第一次命中时 marker 不等，入队并把 `_last_fired[job.id]` 设为该 marker；之后 59 次醒来 marker 不变，`!= marker` 不成立，跳过。分钟切换后 marker 变化，下一分钟第一次命中再触发。没有这层，`*/1` 会每秒触发一次、队列爆炸。1 秒轮询不是为了秒级精度（cron 精度本就是分钟），而是为了分钟切换后尽快发现，最坏延迟 < 1 秒。

**Q4：list_crons 的线程安全 race 具体是什么？怎么修的？**

A：race 在于 `list_crons` 工具会遍历 `scheduler.list_jobs()` 的返回值做 `"\n".join(...)`（`cron.py:128-129`），而 `_loop` 守护线程可能并发 `del self.scheduled_jobs[job.id]`（`cron.py:106`，非 recurring 任务触发后删除）。如果 `list_jobs` 返回的是 `self.scheduled_jobs.values()` 的 live 视图，那么 join 的遍历进行到一半时，另一线程删了 dict 里某个 key，迭代器就会抛 `RuntimeError: dictionary changed size during iteration`。修复是 `list_jobs` 在 `_lock` 内返回 `list(self.scheduled_jobs.values())`（`cron.py:71-73`）——先拷一份引用快照，遍历与删除彻底解耦。同理 `_loop` 自身迭代也用 `list(...)` 快照（`cron.py:101`），因为它循环体内要 `del`。两个写/读点都靠"锁内 list 拷贝"保证安全。

**Q5：recurring 和 one-shot（一次性）任务有什么区别？怎么实现的？**

A：`recurring=True` 的任务每次 cron 命中（且当分钟未触发过）都入队，永驻 `scheduled_jobs`；`recurring=False` 的任务触发一次后从 `scheduled_jobs` 删除（`cron.py:105-106`），不再匹配。实现就在 `_loop` 里：入队后判断 `if not job.recurring: del self.scheduled_jobs[job.id]`。所以 one-shot = schedule 一次 → 到点注入一次 → 自动消失，不需要单独的"已完成"清理。`schedule_cron` 工具的 `recurring` 参数默认 `True`（`cron.py:124`），模型要延时提醒就显式传 `recurring=False`。

**Q6：守护线程怎么停止？stop 之后线程立刻死吗？**

A：`stop` 只把 `self._running = False`（`cron.py:92-93`），是协作式停止，不 join 不强杀。`_loop` 的循环条件是 `while self._running`（`cron.py:96`），标志位为 False 后，线程最多再执行完当前 `time.sleep(1)`（`cron.py:97`）就退出循环、线程结束——所以最坏延迟约 1 秒。另外线程是 `daemon=True`（`cron.py:89`），即使忘了调 `stop`，主进程退出时它也会被自动回收，不会卡住进程。这种"标志位 + daemon"组合对 CLI 场景很合适：简单、不阻塞、进程级兜底。

**Q7：cron_queue 为什么用队列缓冲，而不是守护线程直接调 LLM 执行任务？**

A：为了把"定时触发"和"执行"解耦，复用 agent 单线程串行 turn 的并发模型。守护线程只做 `cron_queue.append(job)`（`cron.py:103`），不碰 client/registry；真正执行在 `make_pre_turn` 的钩子里，由 `AgentLoop` 在每轮 LLM 调用前于主线程 drain 队列、注入 `[Scheduled]` user 消息（`cron.py:108-112`，调用点 `core/loop.py:35-39`）。这样做有三个好处：一是 client/registry 完全不被后台线程触碰，从结构上消除"后台线程调 LLM"的线程安全雷区；二是定时任务天然排在 agent 正常 turn 流之后执行，不会和用户正在进行的对话抢资源；三是注入的是 user 消息，agent 可以像响应真人一样用工具去完成它，复用全套工具能力。代价是触发到执行有最多一个 turn 的延迟——对分钟级 cron 完全可接受。

**Q8：Cron Scheduler 和 Background Tasks（后台任务）有什么区别？**

A：两者都用 daemon 线程，但定位和接入点完全不同。Background Tasks（`ottercode/persistence/background.py`）解决"单次工具调用太慢"——它把 `bash` 等慢命令丢到后台线程跑（`BackgroundRunner.start` 起线程跑 `dispatch_fn`），跑完把结果存起来，再通过 `post_turn` 钩子（`cli/app.py:56`）在 turn 结束后把 `<task_notification>` 注入回去。它是**任务级**的并行：一个具体工具调用 fork 出去跑，主循环继续。Cron Scheduler 解决"按时间触发"——守护线程按分钟匹配 cron，命中的 prompt 进 `cron_queue`，通过 `pre_turn` 钩子（`cli/app.py:94`）在下一轮 LLM 调用前注入。它是**时间级**的触发：到点了塞一条新指令给 agent。一句话：Background 是"这个命令太慢，放后台跑完再告诉我"；Cron 是"到点了，该做这件事了"。前者是单次工具的异步化，后者是周期性/延时任务的注入。两者甚至可以协作——Cron 触发的 prompt 让 agent 起一个 Background 任务去跑慢命令。
