# 13 · Background Tasks —— 慢操作丢后台

> 一句话定位：慢操作(install/build/test)丢守护线程异步跑，agent 继续思考，完成后通知注入下一轮。

## 一、整体架构定位

Background Tasks 解决的核心痛点是**慢 bash 阻塞 agent 思考**。

在 OtterCode 的 agent loop 里，工具调用是**串行同步**执行的：`loop.py:66` 的 `for tc in response.tool_calls:` 一条接一条 dispatch，`loop.py:77` 直接 `self.registry.dispatch(tc.name, tc.input)`。如果某条 bash 是 `pip install`、`pytest`、`cargo build` 这种动辄几十秒甚至几分钟的命令，主循环就被卡死——agent 既不能继续推理，也不能跑别的工具。

本模块的处理路径是：

1. **检测慢操作**：`should_run_background` 判定该工具调用是否该丢后台（`background.py:17-23`）。
2. **起 daemon 线程**：`start` 生成 `bg_id`，记录 `running` 状态，起一个 daemon 线程跑 `_worker`，**立即返回 `bg_id`**，主循环不阻塞（`background.py:25-37`）。
3. **完成后落结果**：`_worker` 调用真正的 `dispatch_fn`，跑完后持锁把结果写进 `_results` 并把状态置 `completed`（`background.py:39-46`）。
4. **collect 通知注入**：每轮 turn 结束时 `_make_bg_post_turn` 调 `collect`，把已完成任务打包成 `<task_notification>` XML，追加到当前消息末尾，下一轮 LLM 就能看到（`background.py:48-63`、`app.py:137-143`）。

agent 全程不阻塞：慢命令在另一条线程跑，主循环继续思考，结果以"异步通知"的形式回灌上下文。

## 二、核心数据结构

整个模块就是 `ottercode/persistence/background.py:10` 的 `BackgroundRunner` 类，状态极简：

```python
# background.py:5-7
SLOW_KEYWORDS = ("install", "build", "test", "deploy", "compile",
                 "docker build", "pip install", "npm install",
                 "cargo build", "pytest", "make")
```

```python
# background.py:11-15
def __init__(self):
    self._tasks: dict[str, dict] = {}     # bg_id -> {tool, command, status}
    self._results: dict[str, str] = {}    # bg_id -> 输出文本
    self._lock = threading.Lock()         # 保护上面两个 dict
    self._counter = count(1)              # 递增计数器，生成 bg_id
```

| 字段 | 类型 | 含义 | 位置 |
|------|------|------|------|
| `_tasks` | `dict[str, dict]` | `bg_id` → `{tool, command, status}`，status 取 `running`/`completed` | `background.py:12` |
| `_results` | `dict[str, str]` | `bg_id` → 任务输出（含可能的 `Error: ...`） | `background.py:13` |
| `_lock` | `threading.Lock` | 所有 `_tasks`/`_results` 访问的互斥锁 | `background.py:14` |
| `_counter` | `itertools.count(1)` | 单调递增，拼 `bg_0001` 这样的 id | `background.py:15` |

五个核心方法：

| 方法 | 作用 | 位置 |
|------|------|------|
| `should_run_background(tool_name, tool_input)` | 判定是否丢后台 | `background.py:17-23` |
| `start(tool_name, tool_input, dispatch_fn)` | 起后台线程，返回 `bg_id` | `background.py:25-37` |
| `_worker(bg_id, tool_name, tool_input, dispatch_fn)` | 线程体：跑任务 + 落结果 | `background.py:39-46` |
| `collect()` | 扫描已完成任务，生成通知 XML，**消费即删** | `background.py:48-63` |
| `has_pending()` | 是否还有 `running` 任务 | `background.py:65-67` |

## 三、核心代码讲解

### 3.1 `should_run_background` —— 慢操作检测（`background.py:17-23`）

```python
# background.py:17-23
def should_run_background(self, tool_name: str, tool_input: dict) -> bool:
    if tool_input.get("run_in_background"):
        return True
    if tool_name != "bash":
        return False
    cmd = str(tool_input.get("command", "")).lower()
    return any(k in cmd for k in SLOW_KEYWORDS)
```

两条触发路径，短路 OR：

1. **显式 flag**：`tool_input["run_in_background"]` 为真就直接后台（`background.py:18-19`）。bash 的 schema 里声明了这个字段（`builtin.py:79`），handler 用 `run_in_background=False` 默认值接住（`builtin.py:81`），模型可以主动表达"这条命令我想后台跑"。
2. **关键字启发式**：只对 `bash` 工具生效（`background.py:20-21`），把命令转小写后看是否包含 `SLOW_KEYWORDS` 里任一词（`background.py:22-23`）。

注意是子串匹配 `k in cmd`，所以 `pip install` 这种多词关键字也能命中，但同样 `cat install.txt` 这种也会误命中——这是启发式的固有取舍，换来零配置。

### 3.2 `start` —— 起线程、立即返回（`background.py:25-37`）

```python
# background.py:25-37
def start(self, tool_name: str, tool_input: dict, dispatch_fn) -> str:
    with self._lock:
        bg_id = f"bg_{next(self._counter):04d}"
        self._tasks[bg_id] = {
            "tool": tool_name,
            "command": tool_input.get("command", ""),
            "status": "running",
        }
    t = threading.Thread(target=self._worker,
                         args=(bg_id, tool_name, tool_input, dispatch_fn),
                         daemon=True)
    t.start()
    return bg_id
```

关键点：

- **`bg_id` 在锁内生成**（`background.py:27`），`f"bg_{next(self._counter):04d}"` 产生 `bg_0001`/`bg_0002`...，`count(1)` 单调递增，无重复。
- **`_tasks` 记录在锁内写入**（`background.py:28-32`），初始 `status="running"`。
- **线程对象在锁外创建启动**（`background.py:33-36`），`daemon=True` 是关键（见第五节）。
- **立即返回 `bg_id`**（`background.py:37`），调用方拿到 id 就能去干别的，不等任务跑完。

`dispatch_fn` 是调用方注入的回调，签名 `dispatch_fn(tool_name, tool_input) -> str`（见 `tests/test_background.py:18-19` 的 `def dispatch(name, inp)`；设计上对应 `registry.dispatch`，但当前 live loop 未接入，仅测试调用）。

### 3.3 `_worker` —— 线程体：不持锁跑、持锁落结果（`background.py:39-46`）

```python
# background.py:39-46
def _worker(self, bg_id, tool_name, tool_input, dispatch_fn):
    try:
        output = dispatch_fn(tool_name, tool_input)
    except Exception as e:
        output = f"Error: {e}"
    with self._lock:
        self._tasks[bg_id]["status"] = "completed"
        self._results[bg_id] = output
```

两段式，锁的粒度是精髓：

1. **执行段不持锁**（`background.py:40-43`）：`dispatch_fn` 可能跑几分钟，全程不持 `_lock`，否则会阻塞 `collect`/`has_pending`/`start`。异常被 `except Exception` 兜成 `f"Error: {e}"` 字符串，**线程不会因任务抛错而挂**。
2. **落结果段持锁**（`background.py:44-46`）：只保护两次 dict 写入，临界区极短。先置 `status="completed"`，再写 `_results`——顺序重要：`collect` 看到 `completed` 时 `_results` 必须已有值（见第四节 race 分析）。

### 3.4 `collect` —— 消费式通知生成（`background.py:48-63`）

```python
# background.py:48-63
def collect(self) -> list[str]:
    out = []
    with self._lock:
        for bg_id, task in list(self._tasks.items()):
            if task["status"] == "completed":
                summary = self._results.get(bg_id, "")[:2000]
                out.append(
                    f"<task_notification>\n"
                    f"  <task_id>{bg_id}</task_id>\n"
                    f"  <status>completed</status>\n"
                    f"  <command>{task['command']}</command>\n"
                    f"  <summary>{summary}</summary>\n"
                    f"</task_notification>")
                del self._tasks[bg_id]
                self._results.pop(bg_id, None)
    return out
```

- **整段持锁**（`background.py:50`），遍历用 `list(...)` 拷贝避免边遍历边删。
- **只捞 `completed`**（`background.py:52`），`running` 任务原样留下，下一轮再 collect。
- **输出截断 2000 字符**（`background.py:53`，`[:2000]`）——比 `run_bash` 的 50000 字符截断（`builtin.py:20`）更狠，因为这是要进 messages 上下文喂给 LLM 的，宁可少给也不爆 token。
- **生成 XML 通知**（`background.py:54-60`），结构化标签便于 LLM 解析。
- **destructive：消费即删**（`background.py:61-62`），`del _tasks[bg_id]` + `_results.pop`，通知不会重复投递。

### 3.5 `_make_bg_post_turn` —— 把通知注入下一轮（`app.py:137-143`）

```python
# app.py:137-143
def _make_bg_post_turn(bg):
    def post_turn(response, messages):
        notifs = bg.collect()
        if notifs and messages and isinstance(messages[-1].get("content"), list):
            for n in notifs:
                messages[-1]["content"].append({"type": "text", "text": n})
    return post_turn
```

- `bg.collect()` 拿到本轮所有已完成任务的 XML 通知（`app.py:139`）。
- **三个守卫**（`app.py:140`）：有通知 + messages 非空 + 最后一条消息的 `content` 是 list（即 assistant 的多块 content）。只有都满足才追加。
- 追加方式是把通知包成 `{"type": "text", "text": n}` 文本块，append 到 `messages[-1]["content"]`（`app.py:141-142`）。这样下一轮 LLM 调用时，assistant 的上一条回复里就挂着"后台任务 X 完成了，输出是 ..."，agent 据此决定下一步。

装配在 `build_agent` 里（`app.py:49-56`）：

```python
# app.py:49-56
if config.enable_persistence:
    from ottercode.persistence.tasks import task_specs
    from ottercode.persistence.background import BackgroundRunner
    for spec in task_specs():
        registry.register(spec)
    bg = BackgroundRunner()
    state["background"] = bg
    post_turns.append(_make_bg_post_turn(bg))
```

`bg` 存进 `state["background"]`（`app.py:55`）供外部驱动，`_make_bg_post_turn(bg)` 注册进 `post_turns`（`app.py:56`），后者在 `post_turn`（`app.py:119-121`）里每轮被遍历调用。

## 四、线程安全

这是本模块最容易出 bug 的地方，也是面试重点。规则只有一条：**所有 `_tasks`/`_results` 的读写都在 `_lock` 下**，但 `_worker` 调 `dispatch_fn` 时**不持锁**。

| 方法 | 持锁段 | 不持锁段 | 位置 |
|------|--------|----------|------|
| `start` | 生成 `bg_id` + 写 `_tasks` | 创建/启动线程 | `background.py:26-32` / `33-36` |
| `_worker` | 写 `status` + `_results` | **`dispatch_fn` 执行** | `background.py:44-46` / `40-43` |
| `collect` | 扫描 + 生成 XML + 删除 | 无 | `background.py:50-62` |
| `has_pending` | 读 `_tasks` | 无 | `background.py:66-67` |

**为什么 `_worker` 调 `dispatch_fn` 必须不持锁？** dispatch 可能跑几十秒到几分钟。若持锁，期间 `collect`（post_turn 每轮调）会被阻塞，`has_pending`（外部查询是否还有活任务）也会被阻塞，`start`（起新后台任务）同样被阻塞——慢任务会把整个后台子系统卡成串行。所以执行段必须在锁外，只有最后的两次 dict 写入进临界区，临界区是微秒级。

**`collect` 是 destructive（消费即删）**（`background.py:61-62`）。一条 `completed` 任务被 collect 一次后就从 `_tasks`/`_results` 删除，通知只投递一次，不会重复注入。这要求 collect 的调用方保证每轮只调一次——`post_turn` 正好每轮一次，语义吻合。

**无 stuck-task race**：`collect` 只扫 `status == "completed"`（`background.py:52`），`running` 任务**绝不**被 collect 删除。`_worker` 在执行段（锁外）时，`_tasks[bg_id]["status"]` 仍是 `running`，collect 看到它会跳过；只有 `_worker` 走到落结果段（`background.py:44-46`）把 status 置 `completed` 后，下一次 collect 才会捞它。所以不会出现"任务还在跑就被删了"的悬空。

**落结果段的写顺序**（`background.py:45-46`）：先 `status="completed"`，再 `_results[bg_id]=output`。看似 `collect` 可能在两步之间插入并看到 `completed` 但 `_results` 还没值——但 `collect` 用的是 `self._results.get(bg_id, "")`（`background.py:53`），缺值兜底空串，不会 KeyError；且两步在同一把锁的同一临界区内，`collect` 要拿锁才能进，实际**不可能**在两步之间插入。写顺序只是防御性的。

## 五、关键设计决策

1. **daemon 线程而非进程/协程**（`background.py:35`，`daemon=True`）：daemon 线程随主进程退出而销毁，不需要显式 join，CLI 退出时不会因还有后台线程在跑而挂住。代价是进程崩溃时在途任务的结果丢失——对 coding agent 这种"丢一次重跑即可"的场景可接受。

2. **`dispatch_fn` 由调用方注入**（`background.py:25, 41`）：`BackgroundRunner` 不 import `Registry`，不知道 dispatch 怎么实现。测试里直接传 `def dispatch(name, inp)`（`tests/test_background.py:18-19`），生产里设计为传 `registry.dispatch`。依赖注入让本模块可单测、不耦合核心 tool 系统。

3. **通知用 XML 格式**（`background.py:54-60`）：`<task_notification>` 带结构化子标签 `<task_id>`/`<status>`/`<command>`/`<summary>`。XML 标签对 LLM 友好（训练数据里大量结构化标记），比纯文本更易让模型稳定解析出"哪个任务、什么状态、输出是什么"，也和 OtterCode 其他机制（如 todo、task notification）的标签风格一致。

4. **`collect` destructive**（`background.py:61-62`）：消费即删，避免通知重复投递污染上下文。简单可靠，省去"已通知"标记位。

5. **输出双截断**：`run_bash` 截 50000 字符（`builtin.py:20`），`collect` 再截 2000（`background.py:53`）。前者防 stdout 爆，后者防 messages 上下文 token 爆——后台结果是要长期留在对话历史里喂 LLM 的，必须更激进。

6. **已知限制：未接入 live 循环的 bash 自动路由**。`should_run_background` 和 `start` 当前**只在测试中被调用**（`tests/test_background.py`），live loop 的 dispatch 路径（`loop.py:77` 的 `registry.dispatch`）是纯同步的，没有 `should_run_background` 分支去改走 `start`。也就是说：现在即便 bash 命令含 `install`，也仍是同步阻塞跑。已接通的只有 `collect` 通知注入这条回路（`app.py:56` 的 post_turn）。`README.md:45` 明确注明："the background task runner is implemented and unit-tested; wiring it into the live agent loop (so slow bash commands are auto-backgrounded) is planned for Phase 2." 这是有意为之的渐进式交付：先把 runner 和通知回路做对，再接自动路由。

## 六、面试可能问到的问题

**Q1：为什么用线程，不用进程或协程？**

A：用线程是因为后台任务调的 `dispatch_fn` 本质是 `registry.dispatch`→`run_bash`（`builtin.py`），后者是 `subprocess` 跑 shell 命令，**真正的阻塞在子进程 IO 上**，Python 层是 IO 等待，GIL 会在 IO 阻塞时释放，所以线程足以让主循环继续跑，不需要多进程。协程不行，因为 `run_bash`/`subprocess` 是同步阻塞调用，没有 `await` 点，协程里照样卡死，除非整体改成 `asyncio`。多进程代价大：需要序列化 dispatch_fn、跨进程传结果、还要管子进程生命周期。线程是这场景的最小可行解。`daemon=True`（`background.py:35`）还顺带解决了退出清理——进程结束线程即销毁。

**Q2：`_worker` 调 `dispatch_fn` 为什么不持锁？持锁不是更安全吗？**

A：持锁会更"安全"但会致命。`dispatch_fn` 跑 `pip install` 可能几分钟，若持 `_lock`，期间 `collect`（post_turn 每轮调，`app.py:139`）、`has_pending`、`start`（起新后台任务）全部阻塞——慢任务会把后台子系统卡成串行，agent 的多后台任务并发能力归零。正确做法是**只保护共享 dict 的读写**，长任务执行放锁外。临界区缩到两次 dict 写入（`background.py:44-46`），微秒级，几乎无争用。这是"锁保护数据、不保护计算"的标准模式。

**Q3：`collect` 为什么设计成 destructive（消费即删）？不删不行吗？**

A：不删会导致通知**重复投递**。`collect` 在 post_turn 里每轮调一次（`app.py:139`），若不删，一个已完成任务会反复生成 `<task_notification>` 追加进上下文，几轮下来 messages 里堆满重复通知，token 爆炸且误导 LLM。destructive 保证"一条完成通知只投递一次"的语义。代价是 collect 不可重放——但这对通知场景正合适：通知本来就是一次性的。`del _tasks[bg_id]` + `_results.pop`（`background.py:61-62`）两条删完，内存也不泄漏。

**Q4：如何检测一个操作该不该后台跑？这套启发式有什么坑？**

A：两条路径（`background.py:17-23`）：显式 `run_in_background` flag 优先短路（`background.py:18-19`）；否则只对 `bash` 工具做关键字子串匹配 `SLOW_KEYWORDS`（`background.py:20-23`）。坑在子串匹配：`cat install.txt`、`echo "run the test suite"`、`grep build .` 都会误命中；`apt-get`、`yarn add`、`go test` 之外的 `go build` 命中但 `go run` 不命中。多词关键字如 `pip install` 能命中，但顺序敏感（`install pip` 不命中）。这是用零配置换精度的取舍——真要精确就得上 flag，所以代码里**两条路径并存**：模型可主动设 `run_in_background=True` 绕过启发式。

**Q5：通知为什么用 XML 格式，不用 JSON 或纯文本？**

A：XML 标签对 LLM 解析友好——训练语料里结构化标签（HTML、SVG、各种 markup）海量，模型对 `<task_id>bg_0001</task_id>` 这种的抽取稳定性高于裸 JSON 字段或散乱文本。而且结构化标签能清晰区分"任务标识/状态/命令/摘要"四个语义块，agent 据此能准确说出"后台任务 bg_0001 完成了，输出是 ..."。纯文本容易和命令本身的输出混在一起。JSON 也行但需要转义、引号，对内嵌多行命令输出不友好。OtterCode 其他机制也用标签风格（如 todo、task），保持一致。注意 `summary` 只截 2000 字符（`background.py:53`），长输出会丢尾，这是防 token 爆炸的有意取舍。

**Q6：后台任务抛异常了怎么办？线程会挂吗？**

A：不会挂。`_worker` 用 `try/except Exception` 包住 `dispatch_fn`（`background.py:40-43`），任何异常都被转成 `f"Error: {e}"` 字符串当作 `output`。随后照常走落结果段：`status="completed"` + `_results[bg_id] = "Error: ..."`（`background.py:44-46`）。`collect` 照样捞它，生成 `<task_notification>`，只是 `<summary>` 里是错误信息（`background.py:53-60`）。agent 下一轮看到"任务完成了但 summary 是 Error: ..."，可以决定重跑或换方案。所以失败不会让线程僵尸、不会让通知丢失、也不会让 agent 永远等不到结果——失败被当作一种"完成"上报。唯一漏的是 `BaseException`（如 `KeyboardInterrupt`），那会真挂线程，但那种情况主进程自己也快退了，daemon 线程随之销毁，符合预期。

**Q7：多个后台任务能并发吗？有没有并发数上限？**

A：能并发，**没有上限**。每次 `start` 都新建一个 daemon 线程（`background.py:33-36`），`_tasks` 里可以同时有多个 `running`。`_lock` 保证它们写 `_tasks`/`_results` 不互踩，`collect` 一次扫描捞所有 `completed`。没有信号量/线程池/队列限制——这是有意的极简设计，假设 agent 不会一次起几十个慢命令。真要限流，可以在 `start` 里加 `threading.Semaphore` 或换成 `ThreadPoolExecutor`，但当前场景不需要。`has_pending`（`background.py:65-67`）就是给外部驱动用来查"还有没有活任务"的，外部可据此决定是否等待或收尾。

**Q8：Background Tasks 和 Cron（机制 s14）都是后台线程 + 通知注入，有什么本质区别？**

A：触发模型完全不同。Background Tasks 是**请求驱动**：agent 发起一次慢工具调用 → `start` 起线程跑**这一次**命令 → 跑完 collect 通知，**一次性**。Cron 是**时间驱动**：`CronScheduler` 按 cron 表达式**周期性**触发，到点就跑，可重复，还有 7 天自动过期（见 cron 模块）。其次是数据流：Background 的任务来自 agent 的工具调用意图（`tool_input`），Cron 的任务来自用户/配置预设的调度表。再者 Background 的结果是**具体命令输出**（截 2000 字符），Cron 的结果是**调度触发的副作用**。两者都用了 daemon 线程 + post_turn 注入的回路模式，但 Background 用 `collect` 的 destructive 队列，Cron 用调度器自己的状态机。简单说：Background 是"把这一次慢活儿挪到边上跑"，Cron 是"到点了自动干一件事"。
