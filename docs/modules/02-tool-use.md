# 02 · Tool Use —— 工具注册与分发

> 一句话定位：ToolSpec + Registry + dispatch 分发映射。新工具注册进 registry，循环不用改。

## 一、整体架构定位

Tool Use 机制解决的核心问题是：**让模型有"手"**。LLM 本身只能输出文本，要让它真正读写文件、跑命令、改代码，必须有一层把"模型想做的事"翻译成"机器执行的动作"的设施。OtterCode 的做法是用一张 **dispatch 映射表**替代硬编码的 if-else 分支：每个工具是一个 `ToolSpec`（名字 + 描述 + 输入 schema + handler），注册进 `Registry` 后，循环只管拿名字去查表、调 handler、把结果塞回 messages。

关键收益是**开放-封闭**：新增工具只要 `registry.register(ToolSpec(...))`，`AgentLoop.run()` 的三阶段循环（调 LLM → 判断 tool_use → dispatch 回灌）一个字都不用改。`ottercode/cli/app.py` 里就是把 builtins、todo、subagent、skill、mcp 工具一个个 register 进同一个 registry；`ottercode/mcp.py` 甚至在运行时把新连上的 MCP 工具 `assemble_into(registry)` 动态注入。循环与工具之间唯一的契约就是 `dispatch(name, input)`。

## 二、核心数据结构

全部定义在 `ottercode/core/tools.py`。

```python
# ottercode/core/tools.py:7-10
@dataclass
class ToolResult:
    content: str
    is_error: bool = False
```

`ToolResult` 是所有 handler 的统一返回外壳。`content` 是要回灌给模型的文本，`is_error` 决定回灌时这条 `tool_result` 是否标记为错误（见 `ottercode/core/loop.py:83-86`，循环会把它原样写进 message 的 `is_error` 字段，模型据此知道工具调用失败、需要换策略）。

```python
# ottercode/core/tools.py:13-18
@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: dict
    handler: callable  # (input: dict) -> ToolResult | str
```

`ToolSpec` 是单个工具的完整描述：`name` 是 dispatch 查表的键；`description` + `input_schema` 会通过 `Registry.specs()` 一起下发给 LLM，让模型知道有哪些工具可用、怎么调；`handler` 才是真正干活的函数。注释明确写了 handler 既可返回 `ToolResult` 也可返回 `str`。

```python
# ottercode/core/tools.py:21-43
@dataclass
class Registry:
    _specs: dict = field(default_factory=dict)

    def register(self, spec: ToolSpec) -> None:
        self._specs[spec.name] = spec

    def specs(self) -> list[dict]:
        return [{"name": s.name, "description": s.description,
                 "input_schema": s.input_schema}
                for s in self._specs.values()]

    def dispatch(self, name: str, input: dict) -> ToolResult:
        ...
```

`Registry` 内部就是一个 `_specs: dict`（名字 → ToolSpec）。`register` 按 name 覆盖式写入（同名校验由调用方保证）；`specs()` 把全部工具拍平成 LLM 要的 `tools` 列表（只暴露 name/description/input_schema，**不暴露 handler**——handler 是实现细节，不能泄露给模型）；`dispatch` 是唯一的执行入口。

```python
# ottercode/core/tools.py:46-51
def safe_path(p: str, cwd: Path | None = None) -> Path:
    base = Path(cwd) if cwd is not None else workdir()
    path = (base / p).resolve()
    if not path.is_relative_to(base.resolve()):
        raise ValueError(f"Path escapes workspace: {p}")
    return path
```

`safe_path` 是文件类工具的路径安全闸门。`base` 默认取 `workdir()`（`ottercode/paths.py`），把用户给的相对路径拼到 base 下再 `resolve()` 展开符号链接和 `..`，最后用 `is_relative_to` 校验结果仍在工作区内——不在就抛 `ValueError`。这是防 `../../etc/passwd` 这类路径逃逸的关键。

## 三、核心代码讲解

**dispatch 的查表 → 调用 → 兜底三段式：**

```python
# ottercode/core/tools.py:33-43
def dispatch(self, name: str, input: dict) -> ToolResult:
    spec = self._specs.get(name)
    if spec is None:
        return ToolResult(f"Unknown tool: {name}", is_error=True)
    try:
        out = spec.handler(**input)
        if isinstance(out, ToolResult):
            return out
        return ToolResult(str(out))
    except Exception as e:
        return ToolResult(f"Error: {e}", is_error=True)
```

三步：(1) `_specs.get(name)` 查表，查不到返回 `is_error=True` 的 `ToolResult`（不抛异常）；(2) `spec.handler(**input)` 把输入字典展开成关键字参数调 handler，返回值若是 `ToolResult` 直接用，若是 `str` 就包一层 `ToolResult(str(out))`（默认 `is_error=False`）；(3) `except Exception` 兜住一切异常，转成 `is_error=True` 的 ToolResult。这三段保证 dispatch **永不向上抛**——这是循环不崩的前提。

**builtin_specs 注册 5 个内置工具：**

`ottercode/core/builtin.py:72-111` 的 `builtin_specs()` 返回一个 `ToolSpec` 列表，覆盖 `bash` / `read_file` / `write_file` / `edit_file` / `glob`。每个 spec 的 handler 都是一个 lambda，把 schema 参数转发给对应的 `run_*` 函数：

```python
# ottercode/core/builtin.py:76-82
ToolSpec("bash", "Run a shell command.",
         {"type": "object",
          "properties": {"command": {"type": "string"},
                         "run_in_background": {"type": "boolean"}},
          "required": ["command"]},
         lambda command, run_in_background=False, cwd=None:
             ToolResult(run_bash(command, cwd))),
```

注意 lambda 签名带了 `run_in_background=False` 和 `cwd=None` 默认值——schema 里声明了 `run_in_background`，模型可能传它，handler 必须能接住（否则 dispatch 的 `**input` 会因多余参数报错，被 except 吞成 is_error）。`run_bash` 自身（`builtin.py:10-24`）并不处理后台逻辑，真正的后台执行走 `ottercode/persistence/background.py` 的线程 worker，那边调的也是 `dispatch_fn`（即 `registry.dispatch`，见 `background.py:41`）。

**safe_path 在文件工具里的 confinement：**

`run_read` / `run_write` / `run_edit` 都先过 `safe_path`：

```python
# ottercode/core/builtin.py:27-29
def run_read(path: str, limit: int | None = None, cwd: Path | None = None) -> str:
    try:
        lines = safe_path(path, cwd).read_text(encoding="utf-8").splitlines()
```

`run_write`（`builtin.py:37-44`）还会 `file_path.parent.mkdir(parents=True, exist_ok=True)` 自动建父目录；`run_edit`（`builtin.py:47-56`）用 `text.replace(old_text, new_text, 1)` 只替换第一处，找不到 old_text 时返回错误字符串而不是抛异常。`run_glob`（`builtin.py:59-69`）则在 `root_dir=base` 限定根目录后，对每个匹配再 `is_relative_to(base.resolve())` 复查一次——双重校验，防 glob 模式（如绝对路径模式）逃逸。

## 四、handler 签名约定

dispatch 调用的是 `spec.handler(**input)`（`tools.py:38`），这定下了一条硬约定：**handler 的形参名必须和 `input_schema` 的 properties key 一一对应**，否则 `**input` 展开会失败。看 builtin 的对照：

| 工具 | schema properties | handler lambda 形参 |
|------|-------------------|---------------------|
| bash (`builtin.py:78-81`) | `command`, `run_in_background` | `command, run_in_background=False, cwd=None` |
| read_file (`builtin.py:85-88`) | `path`, `limit` | `path, limit=None, cwd=None` |
| write_file (`builtin.py:92-95`) | `path`, `content` | `path, content, cwd=None` |
| edit_file (`builtin.py:99-103`) | `path`, `old_text`, `new_text` | `path, old_text, new_text, cwd=None` |
| glob (`builtin.py:107-109`) | `pattern` | `pattern, cwd=None` |

几个要点：

- schema 里 `required` 之外的字段，handler 必须给默认值（如 `limit=None`、`run_in_background=False`），因为模型不一定会传。
- 所有 lambda 都额外带一个 `cwd=None`，但 schema 里**没有**声明 `cwd`——这是给内部测试/子 agent 传工作区用的后门，模型不会也调不到。
- 返回值既可以是 `ToolResult` 也可以是裸 `str`（`tools.py:39-41` 会统一包装）。builtin 的 lambda 都显式包成 `ToolResult(...)`，而 `run_bash` 等底层函数返回的是 `str`（错误也是 `"Error: ..."` 字符串，不是 `is_error`）——也就是说内置工具的错误**没有**走 `is_error=True` 通道，而是以普通文本回灌，只有 dispatch 层的异常和未知工具才会置 `is_error=True`。这是一个值得在面试里点出的细节。

## 五、关键设计决策

1. **dispatch 捕获所有异常，不崩循环**（`tools.py:42-43`）。任何 handler 内部炸了（文件不存在、权限拒绝、subprocess 超时），都被 `except Exception` 兜成 `ToolResult(f"Error: {e}", is_error=True)`。循环（`loop.py:77`）拿到的一定是个合法 ToolResult，下一轮照常进行。这是 agent 能"跌跌撞撞继续干活"而非一报错就退出的根基。

2. **safe_path 用 resolve + is_relative_to 做工作区 confinement**（`tools.py:48-49`）。先 `resolve()` 把 `..` 和符号链接全部展开成绝对真实路径，再判断是否仍在 `base.resolve()` 之下。光拼字符串/用 `startswith` 都会被符号链接或 `..` 绕过，`is_relative_to` 是路径前缀的安全语义比较。

3. **DANGEROUS 黑名单**（`builtin.py:7`）：`["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]`。`run_bash` 在执行前做子串匹配（`builtin.py:13-14`），命中直接返回 `"Error: Dangerous command blocked"`。这是命令层的最低防线，和 `safe_path` 的路径层防线互补。

4. **bash 的 `run_in_background` 参数为后台任务预留**（`builtin.py:79,81`）。schema 声明 + handler 默认值接住，使模型能表达"这条命令我想后台跑"的意图；实际后台执行由 `ottercode/persistence/background.py` 的线程 worker 承接，它把 `dispatch_fn` 放进 daemon 线程（`background.py:33-41`），完成后把摘要以 `<task_notification>` 形式 `collect()` 回灌（`background.py:48-63`）。dispatch 本身保持同步语义，后台是上层装配。

5. **输出截断防 token 爆炸**（`builtin.py:20`）：`run_bash` 把 stdout+stderr 截到 50000 字符；后台 `collect()` 进一步截到 2000（`background.py:53`）。工具输出要进 messages 上下文，不截断会被一条 `ls /` 撑爆。

## 六、面试可能问到的问题

**Q1：为什么用 dispatch map（`_specs` dict）而非 if-else 链？**
A：if-else 每加一个工具就要改 dispatch 函数体，违反开放-封闭；且分支一多就成了不可维护的开关墙。dict 查表是 O(1)、数据驱动的：新工具 `register(ToolSpec(...))` 即可，dispatch 一行 `self._specs.get(name)` 不动。更关键的是 `specs()` 能直接把 registry 内容序列化成 LLM 的 tools 列表——if-else 没法做到"工具集即数据"，MCP 运行时动态注入工具（`mcp.py:assemble_into`）也就无从实现。

**Q2：handler 抛异常为什么不能让循环崩？**
A：因为循环（`loop.py:62-87`）在 `for tc in response.tool_calls:` 里逐个 dispatch，如果某个 handler 异常向上冒泡，整个 `run()` 就挂了，后续 tool_call 不执行、最终文本也不返回，agent 直接死掉。`dispatch` 的 `except Exception`（`tools.py:42-43`）把异常本地化成 `is_error=True` 的 ToolResult，循环照常把它回灌给模型，模型看到错误会自己纠偏重试。这是"容错 agency"的底座。

**Q3：safe_path 如何防 `../../etc/passwd`？**
A：三步（`tools.py:47-50`）：(1) `base / p` 先拼到工作区下；(2) `.resolve()` 把 `..`、符号链接全部展开成规范绝对路径——这一步把 `../../etc/passwd` 变成 `/etc/passwd`；(3) `path.is_relative_to(base.resolve())` 判断展开后的路径是否仍在工作区内，不在就抛 `ValueError`。光用 `startswith` 或禁止 `..` 字符串是不够的：符号链接可以把工作区内的一个文件指向区外，只有 `resolve()` 后比真实路径才可靠。

**Q4：ToolSpec 的 `input_schema` 和模型 tool_use 是什么关系？**
A：`input_schema` 是 JSON Schema，`Registry.specs()`（`tools.py:28-31`）把它随 name/description 一起下发给 LLM（`loop.py:42` 的 `self.registry.specs()`）。模型据此决定调哪个工具、生成符合 schema 的 `input` 字典。模型返回的 `tool_use` block 里的 `input` 就是这个字典，循环把它原样传给 `dispatch(tc.name, tc.input)`（`loop.py:77`），再 `handler(**input)` 展开。schema 是模型与 handler 之间的契约——schema 里声明的 key 必须是 handler 的形参名，schema 没声明的 key 模型不该传（传了 handler 没默认值就会 `**input` 报错）。

**Q5：新工具如何接入？需要改循环吗？**
A：不用改循环。三步：(1) 写一个 handler 函数（形参对齐你想暴露的 schema key，给可选参数默认值）；(2) 构造 `ToolSpec(name, description, input_schema, handler)`；(3) `registry.register(spec)`。`cli/app.py` 里 todo、subagent、skill、mcp 工具都是这么接的。dispatch、specs、回灌逻辑全部复用。唯一要遵守的就是 handler 签名约定（见第四节）和"返回 ToolResult 或 str"。

**Q6：`is_error` 是如何回灌给模型的？内置工具的错误都走 is_error 吗？**
A：循环在 `loop.py:83-86` 把 `result.content` 和 `result.is_error` 原样写进 `tool_result` message，模型看到 `is_error: true` 就知道这次调用失败。但要注意**不是所有错误都走 is_error**：`run_bash`/`run_read` 等底层函数返回的是 `"Error: ..."` 字符串，builtin 的 lambda 把它包成 `ToolResult(run_bash(...))`——`is_error` 取默认值 `False`（`tools.py:9`）。也就是说命令超时、文件不存在这类"业务错误"是以普通文本回灌的；只有 dispatch 层捕获的异常（handler 炸了）和未知工具才置 `is_error=True`。这是一个有意的分层：业务错误让模型自己读文本判断，系统级错误才标 is_error。

**Q7：工具是并发执行的吗？有什么考虑？**
A：循环里 `for tc in response.tool_calls:`（`loop.py:66`）是**串行** dispatch 的，一个 tool_call 跑完再跑下一个。这避免了多工具同时写同一文件的竞态，也简化了 pre/post hook 的语义。唯一的"并发"是后台任务：bash 的 `run_in_background` 意图由 `persistence/background.py` 的 daemon 线程承接（`background.py:33-41`），主循环不阻塞，结果事后 `collect()` 回灌（`background.py:48-63`）。后台 worker 自己也 `except Exception`（`background.py:42-43`）兜底，线程挂了也不影响主循环。

**Q8：DANGEROUS 黑名单有什么局限？**
A：`builtin.py:7` 的 `["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]` 是**子串匹配**（`builtin.py:13`），局限很明显：(1) 只能挡已知危险模式，`rm -rf /home`、`dd if=/dev/zero of=/dev/sda`、`:(){:|:&};:` fork 炸弹都漏过；(2) 子串匹配可被绕过——`su"do"`、`rm -rf  /`（多空格）、`rm -rf $HOME` 都不在列表里；(3) 它是 deny-list 而非 allow-list，默认放行一切。OtterCode 的真正权限层在 `cli/app.py` 的 `PermissionChecker`（`PreToolUse` hook，`loop.py:68-73`），黑名单只是工具内部的最低保命线。生产级 agent 通常用沙箱/容器 + 权限审批（allow-list）替代字符串黑名单。
