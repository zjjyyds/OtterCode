# 10 · System Prompt —— 运行时组装

> 一句话定位：prompt 是组装出来的不是写死的。分段按需拼接，带缓存。

## 一、整体架构定位

System Prompt 模块解决的核心问题是"system prompt 硬编码不灵活"。

最朴素的写法是把一段固定的 system prompt 字符串写死在入口里，模型每轮都看同一句话。这在真实 agent 里很快会撞墙：可用的工具集会随配置开关增减（planning/persistence/team/mcp 各注册一批工具），工作目录会变，记忆库会在对话中增长，规划上下文（技能目录、todo 指引）也是按需累积的。如果 prompt 写死，这些变化要么反映不进去，要么得在每个变化点手写一段字符串拼接逻辑，散落各处难维护。

OtterCode 的做法是把 system prompt 变成**运行时按 context 组装**的产物。组装器 `assemble_system_prompt` 接收一个 context dict，从中取出 `enabled_tools`/`workspace`/`memories`/`extra` 四类信息，拼成若干段落再用 `\n\n` 连接。context 本身由 `update_context` 从工作目录和记忆索引派生，可随时重算。最外层 `get_system_prompt` 再套一层缓存：把 context 序列化成确定性的字符串当缓存键，命中就直接返回上次组装好的 prompt，避免每轮重复拼接。

本质上这是把 system prompt 从"静态常量"重构成"纯函数 of context + memoize"：输入决定输出，相同输入复用结果。函数式 + 缓存，既灵活又不重复付组装成本。

## 二、核心数据结构

### 2.1 context dict

组装器的唯一输入是一个普通 dict，约定四个字段（`ottercode/context/prompt.py:9-21`）：

| 字段 | 类型 | 含义 | 缺省行为 |
|------|------|------|----------|
| `enabled_tools` | `list[str]` | 已注册工具名列表 | `context.get("enabled_tools", [])` → 空列表，工具行变成 `Available tools: `（`prompt.py:12`） |
| `workspace` | `str` | 工作目录 | `context.get('workspace', str(workdir()))` → 回落 `workdir()`（`prompt.py:13`） |
| `memories` | `str` | 注入的记忆文本 | `context.get("memories", "")` → 空，整段记忆省略（`prompt.py:15-16`） |
| `extra` | `str` | 额外段落（保留既有 system_parts） | `context.get("extra", "")` → 空，整段省略（`prompt.py:18-19`） |

注意四个字段全部走 `context.get(..., default)` 取值，缺任一字段都不会报错，组装器对不完整 context 是容错的。

### 2.2 模块级缓存

缓存只有两个模块级变量，单槽（`ottercode/context/prompt.py:5-6`）：

```python
_last_key: str | None = None       # prompt.py:5
_last_prompt: str | None = None    # prompt.py:6
```

`_last_key` 存最近一次的 context 序列化键，`_last_prompt` 存对应的组装结果。这是"只记最近一次"的单槽缓存，不是多键字典——这个选择的影响见第六节 Q6。

### 2.3 三个函数的分工

- `assemble_system_prompt(context) -> str`（`prompt.py:9`）：纯组装，无缓存，无副作用，输入决定输出。
- `get_system_prompt(context) -> str`（`prompt.py:24`）：在 `assemble_system_prompt` 外套一层缓存，相同 context 复用结果。
- `update_context(context, messages) -> dict`（`prompt.py:34`）：从 `workdir()` 和记忆索引派生出一个新的 context dict，供组装器使用。

三者是"派生 → 组装 → 缓存"的流水线：`update_context` 造 context，`get_system_prompt` 查缓存决定要不要调 `assemble_system_prompt`。

## 三、核心代码讲解

### 3.1 assemble_system_prompt —— 分段拼接

`ottercode/context/prompt.py:9-21`：

```python
def assemble_system_prompt(context: dict) -> str:
    parts = [
        "You are a coding agent. Act, don't explain.",
        "Available tools: " + ", ".join(context.get("enabled_tools", [])),
        f"Working directory: {context.get('workspace', str(workdir()))}",
    ]
    memories = context.get("memories", "")
    if memories:
        parts.append(f"Relevant memories:\n{memories}")
    extra = context.get("extra", "")
    if extra:
        parts.append(extra)
    return "\n\n".join(parts)
```

组装逻辑分两层：

1. **基础三段（无条件）**：身份行（`prompt.py:11`）、工具行（`prompt.py:12`）、工作目录行（`prompt.py:13`）。这三段每次都出现，构成 prompt 的稳定骨架。
2. **条件两段（按需）**：`memories` 非空才追加 `Relevant memories:\n{memories}`（`prompt.py:15-17`）；`extra` 非空才追加原文（`prompt.py:18-20`）。两段都用 `if` 守卫，空值直接省略，不会在 prompt 里留下空段落。

最终用 `"\n\n".join(parts)` 连接（`prompt.py:21`），段落间空行分隔。这种"基础段 + 条件段"的结构意味着：context 里给的字段越多，prompt 越长；只给基础三字段时 prompt 最短。测试 `test_assemble_omits_extra_when_empty`（`tests/test_system_prompt.py:48-53`）验证了空 `extra` 与不传 `extra` 产出完全相同，证明 `if` 守卫确实省略了空段。

### 3.2 get_system_prompt —— 序列化缓存键

`ottercode/context/prompt.py:24-31`：

```python
def get_system_prompt(context: dict) -> str:
    global _last_key, _last_prompt
    key = json.dumps(context, sort_keys=True, ensure_ascii=False, default=str)
    if key == _last_key and _last_prompt is not None:
        return _last_prompt
    _last_key = key
    _last_prompt = assemble_system_prompt(context)
    return _last_prompt
```

缓存键的构造是这一段的灵魂（`prompt.py:26`）：

```python
key = json.dumps(context, sort_keys=True, ensure_ascii=False, default=str)
```

三个参数各有用意：

- **`sort_keys=True`**：dict 的 key 按字典序输出。这样 `{"a":1,"b":2}` 和 `{"b":2,"a":1}` 序列化成同一个串，缓存键只取决于"内容是什么"而不取决于"key 写入顺序"。没有它，两次逻辑等价的 context 可能因插入顺序不同而 miss 缓存。
- **`ensure_ascii=False`**：中文等非 ASCII 字符原样输出，不转义成 `\uXXXX`。一方面键更短、可读，另一方面保证"语义相同的中文"序列化结果一致（否则同一句中文在不同环境下转义形态可能不同）。
- **`default=str`**：遇到 JSON 不可序列化的对象（如 `Path`、自定义类）时回落到 `str(obj)`。这是容错网，确保 context 里混进非基本类型时 `json.dumps` 不会抛 `TypeError` 直接崩掉，而是退化为字符串表示——代价是两个不同的 Path 对象若 `str()` 相同会被判等，但对 workspace 这种字符串场景已够用。

命中判断 `key == _last_key and _last_prompt is not None`（`prompt.py:27`）有双重条件：键相等**且**缓存非空。第二个条件保护首次调用（`_last_prompt` 初始为 `None`）和一种边界情况——若某次组装恰好产出空字符串，单看 `key == _last_key` 会误命中，加上 `is not None` 才稳。未命中时更新两变量并调用 `assemble_system_prompt`（`prompt.py:29-30`）。测试 `test_get_system_prompt_caches`（`tests/test_system_prompt.py:20-28`）验证了相同 context 命中、不同 context 失效。

### 3.3 update_context —— 从环境派生 context

`ottercode/context/prompt.py:34-45`：

```python
def update_context(context: dict, messages: list) -> dict:
    memories = ""
    try:
        from ottercode.context.memory import read_memory_index
        memories = read_memory_index()
    except Exception:
        memories = context.get("memories", "")
    return {
        "enabled_tools": list(context.get("enabled_tools", [])),
        "workspace": str(workdir()),
        "memories": memories,
    }
```

这个函数做三件事：

1. **重算 memories**（`prompt.py:35-40`）：先尝试 `from ottercode.context.memory import read_memory_index` 懒加载并读取记忆索引；任何异常（模块不存在、文件读失败）都回落到 `context.get("memories", "")`，即沿用调用方传入的旧值。`read_memory_index()` 读的是 `.memory/MEMORY.md` 索引文件的原文（`ottercode/context/memory.py:76-80`），文件不存在就返回空串。
2. **重算 workspace**（`prompt.py:44`）：直接 `str(workdir())`，从全局工作目录取最新值，不信任调用方传入的 `workspace`。
3. **拷贝 enabled_tools**（`prompt.py:42`）：`list(context.get("enabled_tools", []))` 显式复制成新 list，避免返回的 dict 和调用方共享同一个 list 引用后被意外修改。

返回的是一个**全新的三键 dict**（`prompt.py:41-45`），只有 `enabled_tools`/`workspace`/`memories`，**不带 `extra`**。这点很关键：`extra` 不由 `update_context` 派生，必须由调用方在拿到返回值后自行塞入（见第四节）。另外注意 `messages` 参数在函数体里完全没用到（`prompt.py:34` 签名有，body 不读）——它是一个为未来扩展预留的钩子（比如日后想用消息历史做更智能的记忆筛选），当前是空操作。测试 `test_update_context_derives_workspace`（`tests/test_system_prompt.py:31-36`）验证了 workspace 被派生、enabled_tools 是 list、memories 键存在。

## 四、与 build_agent 的协作

system prompt 的最终取值在 `build_agent` 里分两条路（`ottercode/cli/app.py:103-113`）：

```python
if config.enable_system_prompt:
    from ottercode.context.prompt import get_system_prompt, update_context
    ctx = update_context({"enabled_tools": [s["name"] for s in registry.specs()],
                          "workspace": str(workdir()), "memories": ""}, [])
    # Fold the accumulated system_parts (skills catalog, "use todo_write to
    # plan", etc.) into the assembled prompt so enabling the system-prompt
    # assembler doesn't discard the planning/skills context.
    ctx["extra"] = "\n\n".join(system_parts)
    system = get_system_prompt(ctx)
else:
    system = "\n\n".join(system_parts)
```

理解这段要先看 `system_parts` 是怎么累积起来的。它在函数开头初始化（`app.py:23`）：

```python
system_parts = [f"You are a coding agent at {workdir()}. Use tools to solve tasks. Act, don't explain."]
```

然后在 `enable_planning` 分支里追加两段（`app.py:41-43`）：

```python
system_parts.append("Skills available:\n" + skill_reg.list_catalog() +
                    "\nUse load_skill for full details.")
system_parts.append("Before multi-step tasks, use todo_write to plan.")
```

也就是说，`system_parts` 承载了**规划上下文**：技能目录（catalog）和 todo 指引。这些是 `enable_planning` 开启时才有的内容。

### 4.1 两条路径的对照

- **`enable_system_prompt=False`**（`app.py:113`）：`system = "\n\n".join(system_parts)`，直接把累积的 `system_parts` 拼成 prompt。规划上下文天然在内。
- **`enable_system_prompt=True`**：走组装器。初看 `system = get_system_prompt(ctx)` 似乎更"先进"，但 `assemble_system_prompt` 只认 `enabled_tools`/`workspace`/`memories`/`extra` 四个字段（`prompt.py:9-21`），对 `system_parts` 一无所知。如果只调 `get_system_prompt(ctx)` 而不动 `ctx`，组装出的 prompt 只有身份/工具/工作目录/记忆四段，**`system_parts` 里累积的技能目录和 todo 指理会全部丢失**。

### 4.2 extra 折叠——审查修复的交互 bug

这正是注释（`app.py:107-109`）点出的交互 bug：开启 `enable_system_prompt` 会**静默丢弃** planning/skills 上下文。表现为：用户同时开了 planning 和 system_prompt，结果模型在组装后的 prompt 里看不到技能目录、也不知道要用 `todo_write` 规划——规划能力被系统提示组装器"吃掉"了。

修复手法是 `app.py:110` 这一行：

```python
ctx["extra"] = "\n\n".join(system_parts)
```

把累积好的 `system_parts` 折叠成一个字符串塞进 `ctx["extra"]`。组装器在 `extra` 非空时会原样追加（`prompt.py:18-20`），于是技能目录和 todo 指理作为"额外段落"进入最终 prompt，规划上下文得以保留。

注意这行发生在 `update_context` **返回之后**：因为 `update_context` 返回的 dict 不带 `extra` 键（见 3.3），所以必须由调用方在拿到 `ctx` 后手动补上。这是一种刻意的职责切分——`update_context` 只负责"从环境派生可重算的字段（workspace/memories）"，而 `extra` 是"调用方既有的、不可从环境派生的上下文"，两者来源不同，所以不走同一条派生路径。

测试 `test_assemble_includes_extra_when_present`（`tests/test_system_prompt.py:39-45`）印证了 extra 会被追加且位于基础段之后。

### 4.3 一个值得注意的冗余

折叠 `extra` 后，最终 prompt 里会同时出现两条身份说明：组装器自带的 `"You are a coding agent. Act, don't explain."`（`prompt.py:11`）和 `system_parts[0]` 里的 `"You are a coding agent at {workdir()}. Use tools to solve tasks. Act, don't explain."`（`app.py:23`）。这是一个有意的取舍：组装器的身份行是固定 preamble，`extra` 携带的是更丰富的规划上下文，两者重叠在"Act, don't explain"这句上但不冲突，代价是几 token 的重复。审查时若要消重，可让 `system_parts[0]` 只保留规划专属内容、身份行统一交给组装器，但当前实现优先保证"开 system_prompt 不丢上下文"这一正确性目标。

## 五、关键设计决策

1. **缓存键用 `sort_keys` 序列化求确定性**（`prompt.py:26`）。dict 的插入顺序在 Python 3.7+ 虽然保序，但逻辑等价的两个 context 可能因构造路径不同而 key 顺序不同。`sort_keys=True` 把"内容相等"归一化成"序列化串相等"，让缓存命中只取决于语义而非顺序，是缓存正确性的基础。

2. **memory 走 lazy import，模块可能不存在**（`prompt.py:36-38`）。`update_context` 在函数内部 `from ottercode.context.memory import read_memory_index`，而不是模块顶部 import。这样即使 memory 模块因配置或环境问题不可用（`enable_memory=False` 时它本就不该被强依赖），`update_context` 也能优雅回落到调用方传入的旧 memories，不拖垮整个 system prompt 组装。这是把 memory 做成"可选增强"而非"硬依赖"。

3. **`extra` 字段保留既有 system_parts**（`app.py:110`）。组装器本可以只管自己那四段，但真实场景里 planning 已经在 `system_parts` 里攒了上下文。新增一个 `extra` 通道让调用方把任意既有内容折叠进来，避免"开新机制 = 丢旧上下文"的回归。这是增量演进时的兼容性设计。

4. **`update_context` 每轮可重算**（`prompt.py:41-45`）。函数不持有状态，每次调用都从 `workdir()` 和 `read_memory_index()` 现场重算 workspace 和 memories，返回新 dict。这意味着若把它接到每轮对话的 hook 里，记忆索引的更新能及时反映进 system prompt。当前 `build_agent` 只在启动期调一次（`app.py:105`），但函数本身是为"可重算"设计的——`messages` 参数虽暂未使用，正是为日后按消息历史做更细粒度 context 派生预留的口子。

5. **单槽缓存而非多键字典**（`prompt.py:5-6`）。`_last_key`/`_last_prompt` 只记最近一次。对单 agent CLI 这种"一个进程一个 system prompt"的场景，单槽已足够且零维护成本；多 agent 频繁切换 context 时会 thrashing（见 Q6），但当前架构不触发。

6. **组装器对不完整 context 容错**（`prompt.py:9-21`）。四字段全走 `.get(..., default)`，缺字段不报错只省略对应段落。这让 `update_context` 返回的三键 dict（无 `extra`）也能直接喂给 `assemble_system_prompt`，调用方按需补 `extra` 即可，降低了字段耦合。

## 六、面试可能问到的问题

**Q1：为什么 system prompt 要运行时组装，而不是写死一段？**

A：因为 system prompt 依赖的信息全是运行期才确定的：可用工具集随 `enable_planning`/`enable_persistence`/`enable_team`/`enable_mcp` 等开关动态注册（`app.py` 各 `if config.enable_*` 分支），工作目录由 `workdir()` 决定，记忆索引随对话增长。写死就意味着这些变化反映不进去，或者得在每个变化点手写拼接、散落难维护。运行时组装把 prompt 重构成"纯函数 of context"：`assemble_system_prompt(context)` 输入决定输出（`prompt.py:9-21`），`update_context` 负责派生 context（`prompt.py:34-45`），`get_system_prompt` 再套缓存（`prompt.py:24-31`）。本质是把"静态常量"变成"函数 + memoize"，既灵活又避免重复组装开销，新增信息源只要往 context 里加字段、在组装器里加一段 `if` 即可扩展。

**Q2：缓存键是怎么设计的？为什么用 `json.dumps` 而不是直接比较 dict？**

A：键是 `json.dumps(context, sort_keys=True, ensure_ascii=False, default=str)`（`prompt.py:26`）。直接比较 dict 的问题是：Python 的 `==` 比较 dict 固然能判等值，但缓存需要的是一个**可哈希、可持久比较的键**，dict 本身不可哈希，不能直接当键存。序列化成字符串既能当键又能跨调用比较。三个参数各有用意：`sort_keys=True` 把"内容相等"归一化成"串相等"，消除 key 插入顺序差异导致的假 miss；`ensure_ascii=False` 让中文原样输出、不转义，保证语义一致的中文序列化形态一致；`default=str` 是容错网，遇到 `Path` 等不可 JSON 序列化对象时回落 `str()`，避免 `TypeError` 崩溃。命中条件是 `key == _last_key and _last_prompt is not None`（`prompt.py:27`），第二个条件防止首次调用或空结果误命中。

**Q3：`extra` 字段解决什么问题？为什么不直接用 system_parts？**

A：解决"开启 system_prompt 组装器会丢弃 planning 上下文"的交互 bug。`system_parts` 在 `build_agent` 里累积了技能目录和 todo 指引（`app.py:41-43`），但它存在于 `app.py` 的局部变量里，组装器 `assemble_system_prompt` 对它一无所知、只认 context 的四个字段（`prompt.py:9-21`）。若只调 `get_system_prompt(ctx)` 而不把 `system_parts` 喂进去，组装出的 prompt 就只有身份/工具/工作目录/记忆四段，技能目录和 todo 指理全部丢失——表现为开了 planning 却看不到技能、不知道要规划。修复是把 `system_parts` 折叠成字符串塞进 `ctx["extra"]`（`app.py:110`），组装器在 `extra` 非空时原样追加（`prompt.py:18-20`）。之所以用 `extra` 而不是让组装器直接读 `system_parts`，是因为组装器是通用模块、不该耦合 `build_agent` 的局部变量；`extra` 是一个通用逃生通道，让调用方注入任何"不可从环境派生"的既有上下文。

**Q4：memory 应该注入 system prompt 还是 user message？OtterCode 怎么选的？**

A：两条路各有取舍，OtterCode 实际上**两条都有**，但注入的内容形态不同。注入 system 的好处是常驻、每轮可见、利于 prompt caching 命中；坏处是 system 越长越稀释注意力，且记忆往往只有一部分和当前任务相关。注入 user message 的好处是可按当前消息做相关性筛选、只塞真正相关的、且能随对话演进；坏处是每轮要重算。OtterCode 里：`enable_system_prompt` 时 `update_context` 调 `read_memory_index()` 把**记忆索引原文**（MEMORY.md，即所有记忆的 name+description 目录）塞进 system 的 memories 段（`prompt.py:38`、`memory.py:76-80`）；而 `enable_memory` 时 `make_pre_turn` 用 `load_memories()` 做 **LLM 相关性筛选**后把选中记忆的**正文**注入到最后一条 user message（`memory.py:111-125`、`memory.py:165-172`）。也就是说 system 拿到的是"记忆目录"（便宜、全量、常驻），user 拿到的是"筛选后的记忆正文"（贵、精准、按需）——和技能的 catalog/full-body 两层思路同源。两者可同时开启，存在一定的目录/正文重叠，但定位互补。

**Q5：`update_context` 为什么对 memory 用 lazy import，而不是顶部 import？**

A：因为 memory 是可选增强，不是 system prompt 组装的硬依赖。`update_context` 在函数体内 `from ottercode.context.memory import read_memory_index`（`prompt.py:37`），并用 `try/except Exception` 兜底回落到 `context.get("memories", "")`（`prompt.py:39-40`）。这样即便 memory 模块因 `enable_memory=False`、文件缺失或任何环境问题不可用，system prompt 组装仍能正常工作，只是 memories 段为空或沿用旧值。若放顶部 import，模块缺失会让整个 `prompt.py` 导入失败，连不带 memory 的基础组装都用不了——把可选依赖变成了硬故障点。lazy import + 广捕异常是把"增强项"和"核心路径"解耦的标准手法。代价是每次调 `update_context` 都有一次 import 查找（Python 对已导入模块有缓存，开销极小），可忽略。

**Q6：不同 agent 共享这个缓存吗？模块级全局有什么权衡？**

A：共享。`_last_key`/`_last_prompt` 是模块级全局（`prompt.py:5-6`），进程内所有调用 `get_system_prompt` 的地方共用同一个单槽缓存。权衡是：对单 agent CLI 这种"一个进程基本一个 system prompt"的场景，单槽零维护、命中率高、实现极简；但若是多 agent 频繁切换不同 context 的场景，单槽会 thrashing——A 用 context_a 写入缓存，B 用 context_b 覆盖，A 再来时 miss 重算，缓存形同虚设。更糟的是单槽只记"最近一次"，无法同时缓存两个 agent 的 prompt。改进方向是把单槽换成 `dict[str, str]`（键是序列化串、值是 prompt），用 LRU 控制大小。但当前 OtterCode 是单 agent 架构（`build_agent` 返回一个 loop，`main` 里单线程跑），单槽是恰到好处的选择，复杂的多键缓存属于过早优化。

**Q7：prompt 的段落顺序重要吗？为什么是这个顺序？**

A：重要，但不是绝对。当前顺序是：身份 → 工具 → 工作目录 →（条件）记忆 →（条件）extra（`prompt.py:10-21`）。设计逻辑是从"最稳定、最全局"到"最易变、最具体"：身份行定义 agent 角色和行事风格，是每轮都要强化的基调，放最前；工具行告诉模型有哪些动作可用，紧随其后；工作目录是执行上下文；记忆和 extra 是按需追加的具体内容，放最后。把身份放最前符合"指令在前、上下文在后"的 prompt 习惯，也利于 prompt caching——前缀稳定，后缀变化时缓存前缀仍能命中。`extra` 放最后是有意为之：它承载的是 planning 等调用方既有上下文（`app.py:110`），属于"附加说明"，排在基础骨架之后不抢身份行的注意力。测试 `test_assemble_includes_extra_when_present`（`tests/test_system_prompt.py:44-45`）验证了 extra 确实在 `Available tools` 之后。

**Q8：`update_context` 和 Memory 的 `read_memory_index` 具体怎么协作？注入的是筛选后的记忆吗？**

A：不是筛选后的，是**全量索引原文**。`update_context` 调的是 `read_memory_index()`（`prompt.py:38`），它的实现是直接读 `.memory/MEMORY.md` 文件原文返回、文件不存在返回空串（`memory.py:76-80`）。而 `MEMORY.md` 是由 `_rebuild_index` 生成的"记忆目录"——每个记忆文件一行 `- [name](filename.md) — description`（`memory.py:83-87`），只有名字和一句话描述，**没有正文**。所以 system prompt 里拿到的 memories 段是一份"有哪些记忆可用"的目录，不是记忆内容本身，也不是按当前任务筛选过的。这和 `load_memories()`（`memory.py:111-125`）形成对比：后者会用 LLM 从目录里挑出相关文件名、再读出正文、包进 `<relevant_memories>` 标签注入 user message。两条路分工明确：`update_context` + `read_memory_index` 给 system 提供记忆的全局目录（让模型知道记忆库长什么样），`make_pre_turn` + `load_memories` 给 user message 提供筛选后的相关正文（让模型直接用上具体记忆）。前者是 awareness，后者是 retrieval。
