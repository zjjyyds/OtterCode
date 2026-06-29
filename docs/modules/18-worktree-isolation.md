# 18 · Worktree Isolation —— 工作区隔离

> 一句话定位：各 teammate 干各的 git worktree 目录，互不干扰。任务管目标，worktree 管目录，按 task_id 绑定。

## 一、整体架构定位

team 模式下，多个 teammate 并发跑在同一个 `workdir()` 里。如果它们都直接在主工作区改文件，最典型的灾难就是**两个人同时编辑同一个文件、互相覆盖**，加上 git 索引被多方抢占，提交/检出会乱成一锅粥。Worktree Isolation 这套机制就是冲着这个并发冲突来的。

它的核心思路是**借助 git worktree 拿到原生的目录级隔离**：每个 teammate 不在主工作区操作，而是在 `.worktrees/{name}` 下开辟一个独立的 git worktree，并用一条独立分支 `wt/{name}` 承载它的改动。git worktree 是 git 原生特性——同一个仓库可以同时检出多个工作目录，每个目录挂在不同的分支上，工作目录之间文件物理隔离、互不踩踏。

模块的定位非常克制：它只管**目录和分支的生命周期**（建/删/留），不管任务调度。任务由 Task System（见 `12-task-system.md`）管目标，worktree 管目录，两者通过 `Task.worktree` 字段按 `task_id` 绑定起来——这是"任务-目录"的桥梁。整个模块对外只暴露 3 个工具（`create_worktree` / `remove_worktree` / `keep_worktree`），由 `worktree_specs()` 注册进 tool registry，模型在需要隔离环境时自行调用。

## 二、核心数据结构

全部定义在 `ottercode/team/worktree.py`。这个模块没有定义类实体，数据结构是"约定 + Task 字段"两层。

**目录与分支约定：**

```python
# ottercode/team/worktree.py:8-9
WORKTREES_DIR_NAME = ".worktrees"
VALID_WT_NAME = re.compile(r'^[A-Za-z0-9._-]{1,64}$')
```

- 所有 worktree 落在 `{workdir()}/.worktrees/{name}` 下，`_worktrees_dir()`（`worktree.py:12-15`）负责建目录并返回路径，`worktree_path(name)`（`worktree.py:18-19`）拼出具体 worktree 的绝对路径。
- 每个 worktree 对应一条分支 `wt/{name}`，由 `create_worktree` 通过 `git worktree add -b wt/{name} HEAD` 建立（`worktree.py:47`）。
- `VALID_WT_NAME` 是名字的硬约束：长度 1-64，只允许字母、数字、`.`、`_`、`-`，**显式排除 `/`**——这是防路径逃逸的关键（见第五节）。

**绑定字段（跨模块，存 Task 上）：**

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

`Task.worktree`（`tasks.py:19`）是唯一的绑定桥梁——存的是 worktree 的 `name`，不是路径。绑定动作由 `bind_task_to_worktree`（`worktree.py:84-88`）完成：`load_task` → 设 `task.worktree = worktree_name` → `save_task`。注意这里没有独立的"task↔worktree 映射表"，绑定关系直接寄生在 Task 实体上。

**对外工具集：**`worktree_specs()`（`worktree.py:91-110`）返回 3 个 `ToolSpec`：`create_worktree`（必填 `name`、可选 `task_id`）、`remove_worktree`（必填 `name`、可选 `discard_changes`）、`keep_worktree`（必填 `name`）。

## 三、核心代码讲解

### validate_worktree_name —— 名字守门员

```python
# ottercode/team/worktree.py:22-27
def validate_worktree_name(name: str) -> str | None:
    if not name or name in (".", ".."):
        return "Invalid worktree name"
    if not VALID_WT_NAME.match(name):
        return "Invalid worktree name"
    return None
```

三道关：拒空字符串、拒 `.` 和 `..`、拒一切不满足 `VALID_WT_NAME` 正则的名字。返回 `None` 表示通过，返回字符串表示错误信息。所有 create/remove/keep 入口第一行都是先调它（`worktree.py:41`、`worktree.py:62`、`worktree.py:78`），是整个模块的安全前置。

### create_worktree —— 建目录 + 建分支 + 可选绑定

```python
# ottercode/team/worktree.py:40-52
def create_worktree(name: str, task_id: str = "") -> str:
    err = validate_worktree_name(name)
    if err:
        return f"Error: {err}"
    path = worktree_path(name)
    if path.exists():
        return f"Error: worktree {name} already exists"
    ok, out = _git(["worktree", "add", str(path), "-b", f"wt/{name}", "HEAD"])
    if not ok:
        return f"Error: {out}"
    if task_id:
        bind_task_to_worktree(task_id, name)
    return f"Created worktree {name} at {path}"
```

流程：校验名字 → 检查路径不存在（防重复创建）→ `git worktree add {path} -b wt/{name} HEAD`（从当前 HEAD 拉一条新分支 `wt/{name}` 并检出到 `path`）→ 若给了 `task_id` 就调 `bind_task_to_worktree` 把绑定写回 Task。失败一律返回 `Error: ...` 字符串，不抛异常——这是给模型看的工具返回风格。

### remove_worktree —— 删前查未提交，删目录 + 删分支

```python
# ottercode/team/worktree.py:61-74
def remove_worktree(name: str, discard_changes: bool = False) -> str:
    err = validate_worktree_name(name)
    if err:
        return f"Error: {err}"
    path = worktree_path(name)
    if not path.exists():
        return f"Error: worktree {name} not found"
    if not discard_changes and _count_changes(path) > 0:
        return f"Error: worktree {name} has uncommitted changes; pass discard_changes=true"
    ok, out = _git(["worktree", "remove", str(path), "--force"])
    if not ok:
        return f"Error: {out}"
    _git(["branch", "-D", f"wt/{name}"])
    return f"Removed worktree {name}"
```

流程：校验 → 检查路径存在 → **未提交检查**（`_count_changes(path) > 0` 就拒绝，除非 `discard_changes=True`）→ `git worktree remove --force` 删目录 → `git branch -D wt/{name}` 删分支。未提交检查是防丢工作的关键护栏：默认拒绝删除有改动的 worktree，逼调用方显式传 `discard_changes=true` 才放行。

其中 `_count_changes`（`worktree.py:55-58`）用 `git status --porcelain` 数非空行：

```python
# ottercode/team/worktree.py:55-58
def _count_changes(path: Path) -> int:
    r = subprocess.run(["git", "status", "--porcelain"], cwd=path,
                       capture_output=True, text=True)
    return len([l for l in r.stdout.splitlines() if l.strip()])
```

### bind_task_to_worktree —— 绑定写回 Task

```python
# ottercode/team/worktree.py:84-88
def bind_task_to_worktree(task_id: str, worktree_name: str) -> None:
    from ottercode.persistence.tasks import load_task, save_task
    task = load_task(task_id)
    task.worktree = worktree_name
    save_task(task)
```

注意 `import` 写在函数体内（延迟导入），是为了规避 `team` → `persistence` 的潜在循环依赖。`load_task`/`save_task` 见 `persistence/tasks.py:41-47`。

### keep_worktree —— 信号占位

```python
# ottercode/team/worktree.py:77-81
def keep_worktree(name: str) -> str:
    err = validate_worktree_name(name)
    if err:
        return f"Error: {err}"
    return f"Keeping worktree {name} for review"
```

它只校验名字然后返回一句话——**不删、不绑、不落盘任何状态**。它本质是一个给编排层/模型的语义信号："这个 worktree 留着人工 review，别自动清"。真正的"留着"是靠"不调用 remove_worktree"来实现的。

## 四、任务-目录绑定与并发安全

**绑定桥梁：**`Task.worktree` 字段（`tasks.py:19`）是 task 和目录之间的唯一纽带。`create_worktree(name, task_id)` 在建好 worktree 后调 `bind_task_to_worktree`，把 `name` 写进 `task.worktree`。后续任何拿到 task 的代码都能通过 `task.worktree` 拿到 `worktree_path(name)` 反推出目录，无需查第二张表。

**目录路由：**每个 teammate 的 bash/read/write/edit/glob 工具都带 `cwd` 参数（`ottercode/core/builtin.py:10`、`27`、`37`、`47`、`59`）。`run_bash` 的实现是 `base = Path(cwd) if cwd is not None else workdir()`（`builtin.py:12`），即默认在主工作区，但传 `cwd=worktree_path(name)` 后就路由进自己的 worktree。这样多个 teammate 各自的文件操作就物理落在不同目录上。

**并发隔离的来源：**git worktree 本身就是原生隔离——同一仓库的不同 worktree 检出不同分支（`wt/{name}`），工作目录是不同的物理路径，A 改 `.worktrees/a/` 下的文件，B 改 `.worktrees/b/` 下的文件，文件级天然不冲突；各自的 `git add/commit` 也只动自己分支，不会抢占同一个索引。所以"多 teammate 改同一文件"在隔离生效后不会发生——它们改的是各自 worktree 里的同名文件副本，合并时再走 git 的合并语义。需要强调的是：隔离的并发安全主要靠 git worktree 的物理隔离 + `cwd` 路由，模块自身并没有给 worktree 的 create/remove 加进程级锁。

## 五、关键设计决策

1. **名字正则防路径逃逸。** `VALID_WT_NAME = ^[A-Za-z0-9._-]{1,64}$`（`worktree.py:9`）显式排除 `/`，配合 `validate_worktree_name` 拒 `.`/`..`（`worktree.py:23`）。因为 `name` 直接拼进 `worktree_path(name)` = `.worktrees/{name}`，又拼进 `wt/{name}` 分支名和 `git worktree add` 的路径参数——若 `name` 含 `../`，就可能逃出 `.worktrees` 写到任意目录，或注入恶意分支名。正则把 `name` 钉死成纯文件名片段，从源头堵死逃逸。

2. **`_git` 用 list 参数、不用 `shell=True`。** `_git`（`worktree.py:30-37`）调 `subprocess.run(["git"] + args, ...)`，参数以 list 形式逐个传入，完全不经过 shell 解析。对比 `builtin.py:16` 的 `run_bash` 是 `shell=True`（那是给模型跑任意命令用的，本来就要 shell），这里 `name` 是用户/模型输入，若用 `shell=True` 拼 `git worktree add {path}`，`name` 里的 shell 元字符就会注入。list 形式让 `name` 永远只被当作单个 argv 参数，防注入。

3. **remove 默认查未提交、防丢工作。** `_count_changes(path) > 0` 就拒绝删除（`worktree.py:68-69`），除非显式 `discard_changes=True`。这是"破坏性操作要二次确认"的体现——worktree 里可能是几小时没提交的成果，默认挡下来比删了再抢救安全得多。

4. **绑定存 Task 字段、不另建映射表。** `task.worktree` 直接寄生在 Task 实体上（`tasks.py:19`），不维护独立的 task↔worktree 关系表。好处是绑定随 Task 落盘一起持久化、一起被 `load_task` 读回，没有第二份需要保持一致的状态；坏处是反向查询（"这个 worktree 绑了哪个 task"）需要扫所有 task。

5. **subprocess 30s 超时。** `_git` 设了 `timeout=30`（`worktree.py:33`），防止 git 命令挂死（比如 worktree add 触发钩子或锁等待）拖垮整个 agent。

**已知局限：**
- `_count_changes`（`worktree.py:55-58`）绕过了 `_git` helper，直接 `subprocess.run`，**既没有 30s 超时，也没复用统一的错误处理**——和 `_git` 不一致，是代码风格上的小裂缝。
- `remove_worktree` 里 `_git(["branch", "-D", f"wt/{name}"])`（`worktree.py:73`）的返回值被丢弃，**分支删除是否成功没有检查**。若分支删除失败（例如被别的 worktree 占用），调用方拿到的是"Removed worktree {name}"的成功消息，目录没了但分支残留。
- `keep_worktree` 是纯信号、无副作用、不落盘，"keep"状态没有被任何地方持久化记录，全靠编排层不调 remove 来兑现。
- 模块自身对 create/remove 没有进程锁，并发同名 create 靠 `path.exists()` 检查 + git 自身的原子性兜底，存在理论上的 TOCTOU 窗口。

## 六、面试可能问到的问题

**Q1：为什么用 git worktree，而不是每个 teammate 独立 clone 一份仓库？**

git worktree 和独立 clone 都能拿到目录隔离，但代价不同。独立 clone 要复制整个仓库历史、各自维护 remote、同步靠 push/pull，磁盘和复杂度都高；而且多个 clone 之间是不同仓库实例，分支/提交不共享。git worktree 是**同一个仓库的多个工作目录**，共享同一份 `.git` 对象库，分支 `wt/{name}` 直接在主仓库里建，commit 立刻对其他 worktree 可见，合并/rebase 都是仓库内操作，无需网络。对一个跑在本机、多 teammate 协作的场景，worktree 是更轻、更快、共享语义更自然的选择。

**Q2：如何防 worktree 名字做路径逃逸？**

两道关。第一道 `validate_worktree_name`（`worktree.py:22-27`）显式拒空、拒 `.`、拒 `..`。第二道是 `VALID_WT_NAME = ^[A-Za-z0-9._-]{1,64}$`（`worktree.py:9`）正则，**最关键的是不允许 `/`**。因为 `name` 会拼进 `.worktrees/{name}` 路径、`wt/{name}` 分支名、以及 `git worktree add` 的参数。若 `name` 可以是 `../../etc/xxx`，`worktree_path` 就会逃出 `.worktrees`；若含 shell 元字符又会注入。正则把 `name` 限制成纯文件名片段，再叠加 `_git` 的 list 传参（不经 shell），从路径和命令两层堵死。

**Q3：未提交更改时调 remove_worktree 会怎样？**

默认会被拒。`remove_worktree`（`worktree.py:68-69`）先调 `_count_changes(path)`，若 `git status --porcelain` 有非空输出（即 >0 个改动）且 `discard_changes=False`，直接返回 `Error: worktree {name} has uncommitted changes; pass discard_changes=true`，不删。这是防丢工作的护栏。只有调用方显式传 `discard_changes=True` 才跳过这个检查，继续 `git worktree remove --force` 删目录、`git branch -D` 删分支。

**Q4：task 和 worktree 是怎么绑定的？为什么这么设计？**

通过 `Task.worktree` 字段（`tasks.py:19`）绑定。`create_worktree(name, task_id)` 建好 worktree 后调 `bind_task_to_worktree`（`worktree.py:84-88`），它 `load_task(task_id)` → `task.worktree = name` → `save_task`。设计上没有独立的"task-worktree 映射表"，绑定关系寄生在 Task 实体上。好处：绑定随 Task 一起落盘、一起读回，没有第二份需要保持一致的状态；拿到 task 就能反推目录。代价：反向查询（worktree→task）要扫全部 task。这对"以 task 为中心"的模型是划算的，因为绝大多数访问方向是 task→worktree。

**Q5：多个 teammate 改同一个文件会冲突吗？**

在隔离生效后不会。每个 teammate 的工具调用通过 `cwd` 参数路由进自己的 worktree（`builtin.py:10/27/37/47/59` 的 `cwd` 形参，`run_bash` 里 `base = Path(cwd) if cwd is not None else workdir()`，`builtin.py:12`）。git worktree 是物理隔离的不同目录、不同分支（`wt/{name}`），A 在 `.worktrees/a/src/x.py` 改、B 在 `.worktrees/b/src/x.py` 改，是两个文件副本，互不踩踏。真正的"冲突"只在合并这些分支时才以 git merge conflict 的形式出现——那是合并语义层面的预期行为，不是并发 bug。

**Q6：`_git` 为什么不用 `shell=True`？而 `run_bash` 却用了？**

两者信任边界不同。`_git`（`worktree.py:30-37`）的参数里有用户/模型输入的 `name`，若用 `shell=True` 拼 `git worktree add {path}`，`name` 里的 `;`、`` ` ``、`$()` 等 shell 元字符就会命令注入。所以用 `subprocess.run(["git"] + args, ...)` 的 list 形式，`name` 只被当一个 argv，不经 shell 解析。而 `run_bash`（`builtin.py:16`）本来就是给模型跑任意 shell 命令的工具，**它的设计意图就是要 shell 语义**（管道、重定向、`&&`），用的是模型在受控 sandbox 里跑——那是另一种信任模型。两者的差异是有意的，不是疏漏。

**Q7：`discard_changes` 什么时候该用？**

只在**确认 worktree 里的改动可以丢弃**时用。典型场景：worktree 是为某次一次性实验建的，实验已结束、产物已提取或合并走，残留的未提交改动是垃圾，要连同 worktree 一起清掉。反之，只要里面还有没合并/没提取的工作成果，就**不要**传 `discard_changes=True`，应该让默认的拒绝行为拦下来，先把改动 commit 或迁出再删。`remove_worktree` 默认 `discard_changes=False`（`worktree.py:61`）就是"默认安全、显式放行"的取舍。

**Q8：worktree 的完整生命周期是怎样的？**

四态：未创建 → 活跃 → 保留(review) → 已删除。① `create_worktree(name, task_id)` 从 HEAD 建 `wt/{name}` 分支并检出到 `.worktrees/{name}`，可选绑定到 task（`worktree.py:40-52`）。② 活跃期：teammate 通过 `cwd=worktree_path(name)` 在里面干活、commit 到 `wt/{name}`。③ `keep_worktree(name)`（`worktree.py:77-81`）是语义信号，表示"留着人工 review，别自动清"——它本身无副作用，真正的保留靠编排层不调 remove。④ `remove_worktree(name, discard_changes)` 删目录 + 删 `wt/{name}` 分支，默认拒绝带未提交改动的删除（`worktree.py:61-74`）。绑定关系随 Task 持久化：Task 在，`task.worktree` 就在；worktree 被删后 `task.worktree` 字段不会自动清空（模块没有在 remove 时反向解绑），这是调用方需要注意的一个生命周期缝隙。
