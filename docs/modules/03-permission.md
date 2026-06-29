# 03 · Permission —— 权限治理

> 一句话定位：先划边界，再给自由。pre_tool_use 钩子在工具执行前拦截危险操作。

## 一、整体架构定位

Permission 机制解决的核心问题是：**agent 是有"手"的**。一旦把 `bash`、`write_file`、`edit_file` 这样的工具交给模型，它就可能在一次工具调用里执行 `rm -rf /`、`sudo`、写工作区之外的路径，甚至格式化磁盘。这些操作的破坏性是即时且不可逆的——和"模型说错一句话"完全不是一个量级。所以必须在工具真正**执行之前**插一道闸门，把危险操作挡在 dispatch 之外。

OtterCode 的做法是把这道闸门做成一个 **PreToolUse hook**：`PermissionChecker` 实现了 `check(tool_name, args) -> str | None`，返回 `None` 表示放行，返回字符串表示拒绝原因。通过 `as_pre_tool_use()` 包成一个闭包挂到 `HookBus` 上，`AgentLoop` 在 dispatch 前调用它——只要返回非 `None`，就跳过 `registry.dispatch`，把拒绝原因包成一个 `is_error=True` 的 `ToolResult` 回灌给模型。循环的控制流一个字都不用改，权限完全是以 hook 形式外挂进来的。

这正是 OtterCode 把所有机制都做成 hook 的设计哲学的典型样本：`pre_turn` / `post_turn` / `pre_tool_use` / `post_tool_use` / `llm_call_wrapper` 五个挂载点撑起整个扩展面，`AgentLoop.run()` 的三阶段循环（调 LLM → 判断 tool_use → dispatch 回灌）保持稳定不变。Permission 是**安全工程与 harness 工程的交汇点**——它既是安全策略（deny-list + 工作区逃逸检测），又是 harness 机制（PreToolUse hook 的标准消费者）。理解了它，就理解了"机制如何以非侵入方式接入循环"。

## 二、核心数据结构

全部定义在 `ottercode/permissions.py`，结构非常轻量——一个 deny 列表、一张规则表、一个 checker 类。

```python
# ottercode/permissions.py:5
DENY_LIST = ["rm -rf /", "sudo", "shutdown", "reboot", "mkfs", "dd if=", "> /dev/sda"]
```

`DENY_LIST` 是**绝对禁止**的命令子串黑名单，只针对 `bash` 工具。这些命令的共同特征是：一旦执行后果不可挽回（删根、提权、关机、重启、格式化文件系统、裸写块设备）。注意这是**子串匹配**而非命令解析，所以它拦截的是"意图足够明显的危险命令"，不是通用沙箱——这点会在第五节讨论局限。

```python
# ottercode/permissions.py:8-14
def _escapes_workspace(path_str: str) -> bool:
    base = workdir().resolve()
    try:
        resolved = (base / path_str).resolve()
    except Exception:
        return True
    return not resolved.is_relative_to(base)
```

`_escapes_workspace` 是工作区逃逸检测器，供文件类工具规则调用。它取 `workdir()`（`ottercode/paths.py:7-8`，进程启动时由 `set_workdir` 设定并 `resolve()` 过）作为基目录，把传入的相对路径拼到 base 下再 `resolve()`，然后用 `Path.is_relative_to(base)` 判断结果是否还在工作区内。`resolve()` 会展开 `..`、符号链接、`.` 等一切相对成分到绝对真实路径，所以 `../../etc/passwd`、`symlink_to_outside` 这类把戏都会被"摊平"后暴露真实落点。`try/except` 兜底：任何 resolve 异常（非法路径、权限问题）一律视为逃逸（返回 `True`），走"默认拒绝"的安全侧。

```python
# ottercode/permissions.py:17-25
RULES = [
    {"tools": ["write_file", "edit_file", "read_file"],
     "check": lambda args: _escapes_workspace(args.get("path", "")),
     "message": "Path escapes workspace"},
    {"tools": ["bash"],
     "check": lambda args: any(k in " ".join(args.get("command", "").split())
                                for k in [" rm -rf", " > /etc/", "chmod 777 /"]),
     "message": "Destructive command"},
]
```

`RULES` 是一张**结构化规则表**，每条规则是 `{tools, check, message}` 三元组：`tools` 是该规则适用的工具名列表，`check` 是 `args -> bool` 的判定函数（True 即拒绝），`message` 是拒绝原因。两条规则分别覆盖两类风险：

- **工作区逃逸**（`write_file`/`edit_file`/`read_file`）：调 `_escapes_workspace` 检查 `path` 参数是否越界，防止 agent 读写工作区外的文件。
- **破坏性 bash**：在归一化后的命令里匹配 ` rm -rf`、` > /etc/`、`chmod 777 /` 三个关键字。注意每条关键字都**带前导空格**——`" ".join(cmd.split())` 先把命令按任意空白切分再单空格重组，所以匹配的是"作为独立参数/重定向"的危险片段，而非子串误伤（比如 ` rm -rf` 不会误中 `perform -rf` 这类巧合）。

```python
# ottercode/permissions.py:28-48
class PermissionChecker:
    """A PreToolUse hook that gates tool calls by a deny list and rules."""

    def check(self, tool_name: str, args: dict) -> str | None:
        if tool_name == "bash":
            cmd = args.get("command", "")
            normalized = " ".join(cmd.split())
            for bad in DENY_LIST:
                if bad in normalized:
                    return f"Permission denied: blocked command ({bad})"
        for rule in RULES:
            if tool_name in rule["tools"] and rule["check"](args):
                return f"Permission denied: {rule['message']}"
        return None

    def as_pre_tool_use(self):
        def pre_tool_use(tool_call):
            return self.check(tool_call.name, tool_call.input)
        return pre_tool_use
```

`PermissionChecker` 是无状态的（构造不存任何字段），docstring 直接点明它的身份："A PreToolUse hook that gates tool calls by a deny list and rules"。`check` 是核心判定入口，`as_pre_tool_use` 是适配器——把 `(tool_name, args)` 的判定签名转成 hook 期望的 `(tool_call)` 闭包签名，从 `tool_call.name` / `tool_call.input` 取参。这种"核心逻辑 + 适配器"的二分让 `check` 可以脱离 hook 单独单测，也方便别处复用。

## 三、核心代码讲解

### check：deny-list 在前，RULES 在后

`check`（`ottercode/permissions.py:31-43`）的执行顺序是**先 deny-list、再 RULES**，且 deny-list 只对 `bash` 生效：

```python
# ottercode/permissions.py:32-39
if tool_name == "bash":
    cmd = args.get("command", "")
    # Collapse all whitespace runs to single spaces so the deny list
    # can't be bypassed with extra spacing (e.g. "rm  -rf /").
    normalized = " ".join(cmd.split())
    for bad in DENY_LIST:
        if bad in normalized:
            return f"Permission denied: blocked command ({bad})"
```

对 `bash`，先取出 `command` 参数，做**空白归一化**：`" ".join(cmd.split())` 利用 `str.split()` 无参时"按任意长度空白切分、且去掉首尾空白"的特性，把 `rm  -rf /`（双空格）、`rm\t-rf /`（tab）、`  rm -rf /`（前导空格）统统归一成 `rm -rf /`，再对归一化后的串做 deny-list 子串匹配。代码注释（`ottercode/permissions.py:34-36`）直接点明了这是为了堵"双空格绕过"的口子——这条注释来自审查修复提交 `d5734c2 fix(permissions): normalize whitespace so deny-list can't be bypassed`，最初的实现（`0f5adb9`）没有归一化，`rm  -rf /` 因为 `DENY_LIST` 里是 `"rm -rf /"` 单空格而漏网。命中即返回带具体 `bad` 的拒绝原因。

非 bash 工具跳过 deny-list，直接进 RULES 循环：

```python
# ottercode/permissions.py:40-43
for rule in RULES:
    if tool_name in rule["tools"] and rule["check"](args):
        return f"Permission denied: {rule['message']}"
return None
```

逐条规则判定：工具名命中且 `check(args)` 为真则返回拒绝原因；全部通过返回 `None`（放行）。注意这里的短路语义——**第一条命中的规则即返回**，所以规则顺序有意义：deny-list（绝对禁止、命中即挡）优先于 RULES（结构化判定）。返回的字符串格式统一为 `Permission denied: <原因>`，这个字符串最终会原样成为 `ToolResult.content` 回灌给模型，所以它既是日志、也是给模型看的"为什么被拒"的解释。

### _escapes_workspace：resolve 摊平一切相对成分

`_escapes_workspace`（`ottercode/permissions.py:8-14`）的核心是两次 `resolve()` + 一次 `is_relative_to`：

```python
# ottercode/permissions.py:9-14
base = workdir().resolve()
try:
    resolved = (base / path_str).resolve()
except Exception:
    return True
return not resolved.is_relative_to(base)
```

`workdir()` 返回的 `_workdir` 在 `set_workdir`（`ottercode/paths.py:11-13`）里已经 `resolve()` 过一次，这里再 `resolve()` 一次是双保险。`base / path_str` 把用户给的相对路径拼到工作区下（若 `path_str` 本身是绝对路径，`/` 会直接取后者），`.resolve()` 展开 `..` 和符号链接到真实绝对路径。`is_relative_to(base)` 判断真实落点是否仍在 base 子树内——不在则逃逸。

为什么 `resolve()` 能防符号链接逃逸？因为 `resolve()` 会跟随符号链接到最终目标。若工作区内有个 `./evil -> /etc` 的符号链接，`base / "evil/passwd"` 经 `resolve()` 后变成 `/etc/passwd`，`is_relative_to(base)` 为 False，逃逸被识破。`try/except` 兜底返回 `True`（拒绝）体现**故障安全（fail-safe）**原则：宁可误拒合法路径，也不放过可疑路径。

### as_pre_tool_use：从判定函数到 hook 闭包

`as_pre_tool_use`（`ottercode/permissions.py:45-48`）是个轻量适配器：

```python
# ottercode/permissions.py:45-48
def as_pre_tool_use(self):
    def pre_tool_use(tool_call):
        return self.check(tool_call.name, tool_call.input)
    return pre_tool_use
```

它返回一个闭包 `pre_tool_use(tool_call)`，从 `tool_call` 上取 `name` 和 `input` 两个字段调 `check`。这个签名正好是 `HookBus.as_pre_tool_use()`（`ottercode/hooks.py:26-29`）返回的 `pre_tool_use(tool_call)` 期望的形状——也就是说 checker 的闭包会被 HookBus 包一层后注册成 loop 的 `pre_tool_use`。

### loop.py：拒绝即跳过 dispatch，原因回灌模型

`AgentLoop.run()` 在工具分发循环里调用 `pre_tool_use`（`ottercode/core/loop.py:65-87`）：

```python
# ottercode/core/loop.py:65-77
results = []
for tc in response.tool_calls:
    denied = None
    if self.pre_tool_use:
        try:
            denied = self.pre_tool_use(tc)
        except Exception as e:
            print(f"[warn] pre_tool_use hook failed: {e}", file=sys.stderr)
            denied = None
    if denied is not None:
        result = ToolResult(denied, is_error=True)
    else:
        result = self.registry.dispatch(tc.name, tc.input)
```

对每个 `tool_call`：先置 `denied = None`；若 loop 装了 `pre_tool_use` 就调用它取返回值。**返回非 None 即拒绝**——此时**根本不调 `registry.dispatch`**，而是直接 `ToolResult(denied, is_error=True)`，把拒绝原因当成工具结果。`try/except` 包住 hook 调用，异常时打 warn 并**降级为放行**（`denied = None`）——这是有意的权衡：权限 hook 自己崩了不能把整个 agent 拖死，宁可在异常轮放行也不卡死循环（代价是异常时该轮失去保护，靠后续轮次的规则补救）。

```python
# ottercode/core/loop.py:83-87
results.append({"type": "tool_result",
                "tool_use_id": tc.id,
                "content": result.content,
                "is_error": result.is_error})
messages.append({"role": "user", "content": results})
```

拒绝结果和正常结果走**同一条回灌通道**：组装成 `tool_result`（带 `is_error=True`、`content` 为拒绝原因），作为 `user` 消息追加进 messages。下一轮 LLM 调用模型就会看到"这次 bash 调用被拒了，原因是 Permission denied: blocked command (rm -rf /)"，从而有机会自纠——这正是"权限是建议不是硬墙"的落点（见第五节）。

## 四、作为 PreToolUse hook 挂载

Permission 的挂载发生在 `ottercode/cli/app.py` 的 `build_agent` 里，和 HookBus 是绑在一起的：

```python
# ottercode/cli/app.py:69-76
if config.enable_hooks or config.enable_permissions:
    from ottercode.hooks import HookBus
    hook_bus = HookBus()
    if config.enable_permissions:
        from ottercode.permissions import PermissionChecker
        hook_bus.register("PreToolUse", PermissionChecker().as_pre_tool_use())
    pre_tool_use = hook_bus.as_pre_tool_use()
    post_tool_use = hook_bus.as_post_tool_use()
```

挂载链路是三层包装：`PermissionChecker.check` → `as_pre_tool_use()` 闭包 → `HookBus.register("PreToolUse", ...)` → `hook_bus.as_pre_tool_use()` 再包一层。`HookBus`（`ottercode/hooks.py:6-29`）是个简单的事件总线：

```python
# ottercode/hooks.py:3
EVENTS = ("PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop")

# ottercode/hooks.py:16-24
def register(self, event: str, callback) -> None:
    self._hooks.setdefault(event, []).append(callback)

def trigger(self, event: str, *args):
    for cb in self._hooks.get(event, []):
        result = cb(*args)
        if result is not None:
            return result
    return None
```

`EVENTS` 定义了四种事件；`register` 把回调追加到对应事件的列表里（**支持多 hook**，按注册顺序执行）；`trigger` 依次调用回调，**第一个返回非 None 的结果即短路返回**——这正是 PreToolUse 的"任一 hook 反对即拒绝"语义。`as_pre_tool_use`（`ottercode/hooks.py:26-29`）把 `trigger("PreToolUse", tool_call)` 包成 loop 期望的 `pre_tool_use(tool_call)` 签名。

为什么要套 HookBus 这一层、而不是直接把 `checker.as_pre_tool_use()` 塞给 loop？因为 HookBus 允许**多个 PreToolUse hook 共存**且按序短路。今天只有 PermissionChecker 一个消费者，明天加个审计 hook、限流 hook，只要 `register("PreToolUse", ...)` 即可，loop 和 checker 都不用改。`config.enable_hooks or config.enable_permissions` 这个条件也值得注意：单独开 hooks（不要 permissions）也建 bus，单独开 permissions 也建 bus——bus 是基础设施，permissions 是它的一个消费者。

最终 loop 在 `build_agent` 末尾装配（`ottercode/cli/app.py:123-126`）：

```python
# ottercode/cli/app.py:123-126
loop = AgentLoop(client, registry, system,
                 pre_turn=pre_turn, post_turn=post_turn,
                 pre_tool_use=pre_tool_use, post_tool_use=post_tool_use,
                 llm_call_wrapper=llm_call_wrapper)
```

`pre_tool_use`（可能是 `None`，当 hooks 和 permissions 都没开时）作为构造参数传给 `AgentLoop`，存为 `self.pre_tool_use`，在 `run()` 的工具循环里被调用。整条链路是**纯依赖注入**：loop 不知道 hook 是谁、有几条，只知道"调它、看返回是不是 None"。

整个反馈闭环是：模型发起 `bash rm -rf /` → loop 调 `pre_tool_use(tc)` → HookBus.trigger → checker 闭包 → `check("bash", {...})` → 命中 DENY_LIST → 返回 `"Permission denied: blocked command (rm -rf /)"` → loop 据此 `ToolResult(原因, is_error=True)` → 回灌 `tool_result` → 模型看到拒绝并自纠。**拒绝作为 tool_result 而非异常**，是这套设计的关键选择——见下一节。

## 五、关键设计决策

**1. 空白归一化防双空格绕过（审查修复）。** 这是最值得讲的决策。最初的 deny-list 匹配（`0f5adb9`）直接对原始 `command` 做子串匹配，`DENY_LIST` 里是 `"rm -rf /"` 单空格。攻击者（或模型的"创造性"输出）只要写 `rm  -rf /`（两个空格）就让子串匹配失配——因为 `"rm -rf /" not in "rm  -rf /"`。审查提交 `d5734c2` 的修复就是在匹配前加一行 `normalized = " ".join(cmd.split())`，把任意空白归一成单空格。这是个典型的**安全代码必须做输入规范化**的教训：任何基于子串/正则的安全检查，都要先把输入拉到规范形式，否则"等价但不同形"的输入就是绕过通道。注释也写得很直白（`ottercode/permissions.py:34-36`），说明这是有意识的防御。

**2. deny-list + RULES 双层防御。** 为什么不只用一层？两层解决的问题不同：`DENY_LIST` 是**绝对禁止的命令子串**（`rm -rf /`、`sudo`、`shutdown`...），粒度粗、命中即挡，是"毫无疑问的危险"；`RULES` 是**结构化判定**，`_escapes_workspace` 要做路径解析、破坏性 bash 规则要匹配特定模式（` rm -rf`、` > /etc/`、`chmod 777 /`）。deny-list 是快速短路的第一道闸，RULES 是更精细的第二道。两层独立、各管一摊，`check` 里 deny-list 优先短路也符合"绝对危险先挡"的直觉。

**3. `is_relative_to` + `resolve` 防符号链接逃逸。** 工作区逃逸检测不靠字符串比对 `..`（太容易绕：`a/../../../etc`），而是 `resolve()` 把路径彻底摊平到真实绝对路径再判 `is_relative_to(base)`。这样 `..`、`.`、符号链接、绝对路径覆盖都被一次性消化掉，落点真实可信。`_escapes_workspace` 的 `try/except` 兜底返回 `True`（拒绝）是 fail-safe：路径解析出任何异常都走拒绝侧，不给可疑路径放行。

**4. 拒绝作为 tool_result 回灌，而非抛异常。** 这是最有哲学意味的决策。如果权限拒绝抛异常，loop 只能 catch 后终止或重试，模型根本不知道"为什么被拒"，下一轮还会犯同样的错。把拒绝原因包成 `is_error=True` 的 `ToolResult` 走正常回灌通道，模型看到的是"这次调用失败了，原因是 X"——和工具真实报错（比如文件不存在）在模型看来是**同构的反馈**。模型据此可以学习："rm -rf / 不行，那我换个安全的删除方式"。这就引出下一决策。

**5. 权限是"建议"不是"硬墙"。** Permission 拦的是**这一次**工具调用，不是永久剥夺模型用某工具的能力。模型被拒后完全可以换方式：被 `rm -rf /` 挡了，可以改用逐个 `rm`；被工作区逃逸挡了，可以改写工作区内路径。这是 agent 系统的现实——你无法在 bash 这个图灵完备壳子上做完美沙箱，过度硬墙只会让 agent 卡死；不如把危险挡掉、把原因告诉模型、让它自纠，把"安全"变成"可引导的行为约束"。这与"硬墙"思路（比如直接 kill 进程、或永久禁用 bash）形成对比，OtterCode 选了软约束。

**6. 路径检查用 `resolve()` 而非 `os.path.abspath`。** `abspath` 只拼当前工作目录、不展开符号链接；`resolve()` 会真实跟随 symlink。对于防逃逸，`resolve()` 才是对的——`abspath` 会让 `./symlink_to_etc` 看起来还在工作区内。

**已知局限（诚实面对）：**

- **deny-list 子串匹配可被编码/变形绕过。** `$IFS` 变量替换、`\x72m` 八进制、`r''"m" -rf /` 拼接、`base64 -d | sh` 间接执行——子串匹配对这些都无能为力。子串黑名单本质上是"挡明显的、挡不了的"。bash 是图灵完备的壳子，任何子串/AST 静态检查都无法穷尽动态构造的命令。
- **bash 本质无沙箱。** OtterCode 没有引入 seccomp、namespace、cgroup 这类内核级隔离。一旦某个变形命令绕过 deny-list 和 RULES，它就以 loop 进程的权限真实执行了。真正的沙箱需要容器/虚拟化，那是另一层工程，Permission 模块明确没有承担。
- **RULES 的 bash 关键字列表是手工维护的。** `[" rm -rf", " > /etc/", "chmod 777 /"]` 三个模式覆盖面有限，新出现的破坏性模式（如 `:(){:|:&};:` fork 炸弹、`curl ... | sh`）不会被拦。

这些局限是"轻量 hook 式权限"的固有代价——它换来了零侵入循环、易扩展、可解释的好处，代价是不提供硬安全保证。生产环境若需强隔离，应在外层套容器。

## 六、面试可能问到的问题

**Q1：权限检查挂在哪个挂载点？为什么选这个点？**

A：挂在 **PreToolUse** 挂载点。`PermissionChecker.as_pre_tool_use()` 返回的闭包经 `HookBus.register("PreToolUse", ...)` 注册（`ottercode/cli/app.py:72-74`），`hook_bus.as_pre_tool_use()` 包成 loop 的 `pre_tool_use`（`ottercode/cli/app.py:75`），在 `AgentLoop.run()` 的工具分发循环里、`registry.dispatch` **之前**调用（`ottercode/core/loop.py:68-70`）。选这个点是因为权限的语义就是"执行前拦截"——必须在真正 dispatch 之前判定，否则危险操作已经执行了，拦就没意义了。PreToolUse 是 OtterCode 五个挂载点里唯一"在工具执行前、能阻止执行"的，天然适配。

**Q2：为什么拒绝要作为 tool_result 回灌，而不是抛异常？**

A：为了让模型**看到拒绝原因并自纠**。抛异常的话，loop 只能 catch 后终止或盲目重试，模型感知不到"为什么被拒"，下一轮还会犯同样的错。把拒绝原因包成 `ToolResult(denied, is_error=True)`（`ottercode/core/loop.py:74-75`）走正常回灌通道，模型看到的是和工具真实报错同构的反馈——"这次 bash 失败了，原因是 blocked command (rm -rf /)"，于是可以改用安全方式。这把"安全拦截"变成了"可引导的行为约束"，而不是卡死 agent 的硬墙。代价是模型可能换一种方式继续尝试，但那是 agent 系统的本性，比卡死强。

**Q3：deny-list 当初是怎么被双空格绕过的？怎么修的？**

A：最初实现（`0f5adb9`）直接对原始 `command` 做子串匹配，`DENY_LIST` 里是 `"rm -rf /"` 单空格。`"rm -rf /" in "rm  -rf /"`（两个空格）为 False，所以 `rm  -rf /` 漏网——同理 tab、前导空格、`\t` 都能绕。审查提交 `d5734c2` 的修复是在匹配前加 `normalized = " ".join(cmd.split())`（`ottercode/permissions.py:36`）：`str.split()` 无参时按任意长度空白切分并去首尾，`" ".join` 重组为单空格，`rm  -rf /` / `rm\t-rf /` / `  rm -rf /` 都归一成 `rm -rf /` 再匹配。教训是：**任何基于子串/正则的安全检查，必须先把输入规范到统一形式**，否则"等价但不同形"的输入就是绕过通道。这是一次典型的输入规范化（input normalization）安全修复。

**Q4：工作区逃逸是怎么检测的？符号链接能绕过吗？**

A：`_escapes_workspace`（`ottercode/permissions.py:8-14`）做的是：`base = workdir().resolve()`，`resolved = (base / path_str).resolve()`，`return not resolved.is_relative_to(base)`。符号链接**不能**绕过——因为 `resolve()` 会跟随符号链接到最终真实目标。若工作区内有 `./evil -> /etc`，`base/"evil/passwd"` 经 `resolve()` 变成 `/etc/passwd`，`is_relative_to(base)` 为 False，逃逸被识破。`..`、`.`、绝对路径覆盖同理都被 `resolve()` 摊平。`try/except` 兜底返回 `True`（拒绝）是 fail-safe：解析异常一律走拒绝侧，不放过可疑路径。注意它防不了"工作区内本就存在的危险文件"——它只管"路径是否越界"，不管"界内的文件是否安全"。

**Q5：权限是硬墙还是建议？模型被拒后能换方式吗？**

A：是**建议（软约束）**，不是硬墙。Permission 拦的是"这一次"工具调用，不永久剥夺模型用某工具的能力。模型被 `rm -rf /` 挡了，可以改用逐个 `rm`；被工作区逃逸挡了，可以改写工作区内路径——loop 和 Permission 都不会阻止这种重试。这是有意的：bash 图灵完备，完美硬墙只会让 agent 卡死；不如挡掉明显危险、把原因告诉模型、让它自纠。代价是模型可能换一种没被规则覆盖的方式继续，所以 Permission 不是安全保证，而是行为引导。要硬墙得靠外层容器/namespace 隔离，那超出本模块职责。

**Q6：bash 本质无法完全沙箱，Permission 怎么应对这个局限？**

A：诚实地说，**它没有完全应对，而是有意识地划定了职责边界**。deny-list 子串匹配挡不住 `$IFS` 替换、八进制编码、`base64|sh` 间接执行、fork 炸弹等变形；RULES 的三个手工关键字模式覆盖面也有限。OtterCode 没有引入 seccomp/namespace/cgroup 内核级隔离，一旦变形命令绕过静态检查，就以 loop 进程权限真实执行。Permission 的设计哲学是"轻量、零侵入、可解释、易扩展"——用 hook 形式接入循环（`ottercode/core/loop.py` 控制流一字不改），换来的代价就是不提供硬安全保证。生产环境要强隔离应在外层套容器。这个权衡是 agent harness 工程的现实：在"易扩展"和"强隔离"之间，OtterCode 选了前者，把后者交给部署层。

**Q7：PermissionChecker 的 `_escapes_workspace` 和 `core/tools.py` 的 `safe_path` 是什么关系？**

A：两者**职责不同、不可互相替代**，是纵深防御的两层。`_escapes_workspace`（`ottercode/permissions.py:8-14`）是 **PreToolUse 阶段的预检**：返回 bool，命中则拒绝执行、原因回灌模型，工具 handler 根本不会被调。`safe_path`（`ottercode/core/tools.py:46-51`）是 **工具 handler 内部的路径解析**：返回 `Path` 供 handler 读写，越界则**抛 `ValueError`**，由 `Registry.dispatch` 的 `try/except`（`ottercode/core/tools.py:37-43`）兜底成 `ToolResult(is_error=True)`。两者逻辑几乎一样（都是 `resolve()` + `is_relative_to`），但 `_escapes_workspace` 是"门卫"（执行前挡）、`safe_path` 是"保险绳"（执行中再验一次）。即便 PreToolUse hook 没开（`enable_permissions=False`），`safe_path` 仍兜底；即便 hook 开了，handler 内 `safe_path` 仍是最后一道防线。这是经典的**纵深防御（defense in depth）**：同一风险在多个层级独立校验，任一层失效不致全线失守。

**Q8：多个 PreToolUse hook 同时注册会怎样？顺序有意义吗？**

A：`HookBus` 用 list 存 hook（`ottercode/hooks.py:14`），`register` 追加（`ottercode/hooks.py:16-17`），`trigger` 按**注册顺序**依次调用、**第一个返回非 None 即短路**（`ottercode/hooks.py:19-24`）。所以顺序有意义：先注册的 hook 先判、先短路。今天只有 PermissionChecker 一个（`ottercode/cli/app.py:74`），将来加审计/限流 hook 时，靠注册顺序决定谁先判。短路语义意味着"任一 hook 反对即拒绝"——这是 PreToolUse 的合理语义：只要有一个 hook 认为该拦，就不该执行。注意 loop 侧对 hook 异常是降级放行的（`ottercode/core/loop.py:71-73`，catch 后 `denied=None`），所以某个 hook 崩了不会卡死循环，代价是该轮失去那个 hook 的保护——这是"可用性优先于安全性"的权衡，和 `_escapes_workspace` 的 fail-safe（安全侧优先）方向相反，但场景不同：路径检测是确定性逻辑要严，hook 编排是基础设施要稳。
