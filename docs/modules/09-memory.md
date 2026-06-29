# 09 · Memory —— 记住该记的，忘掉该忘的

> 一句话定位：跨会话的持久记忆。三子系统：选择(相关记忆)、提取(从对话抽记忆)、合并(去重整合)。

## 一、整体架构定位

Memory 机制（机制编号 s09）解决的是 agent 的**跨会话失忆**问题。

一个纯靠上下文窗口跑的 agent，每开一个新会话都是从零开始：上一轮对话里你告诉它的「这个项目用 4 空格缩进」「别动 `gen/` 目录」「用户偏好简洁回答」——这些事实全部丢失，下次还得重新交代。上下文压缩（机制 s08 / `compact.py`）只能在一个会话**内部**腾空间，它把长对话摘要成一段 `[Compacted]` 文本塞回 `messages[]`，会话一结束就灰飞烟灭。Memory 要解决的是另一个维度：**把值得长期记住的东西落到磁盘，下次会话开局就能捞回来**。

OtterCode 的做法是把记忆做成工作目录下的纯文本文件：

- 记忆实体存放在 `.memory/{slug}.md`，每个文件由 **YAML frontmatter（name / description / type）+ markdown body** 组成，既是数据又是人可读文档。
- `.memory/MEMORY.md` 是一个自动维护的索引文件，列出所有记忆的 name + description，作为给 LLM 看的「目录」。
- 围绕这套存储有三个子系统：**选择**（按当前对话相关性挑记忆注入）、**提取**（从最近对话里抽出值得持久化的事实）、**合并**（记忆数量超阈值时去重整合）。

和上下文压缩的关键区别一句话讲清：**压缩是单会话内腾空间（in-process，易失），Memory 是跨会话持久（on-disk，持久）**。两者互补——`compact` 管 `messages[]` 的体积，`memory` 管跨会话的状态延续。模块文件：`ottercode/context/memory.py`，在 `cli/app.py::build_agent` 里按 `config.enable_memory` 注入（默认关闭，`core/config.py:23,37`）。

## 二、核心数据结构

### 2.1 `.memory/{slug}.md` —— 单条记忆文件

每条记忆是一个 markdown 文件，文件名由 name 经 `_slug` 清洗得到。文件格式（由 `write_memory_file` 写出，`memory.py:55-65`）：

```markdown
---
name: "用户偏好简洁回答"
description: "回答尽量短，少用列表"
type: "feedback"
---

这里是记忆的正文 body……
```

frontmatter 三个字段：
- `name`：记忆名，同时决定文件 slug。
- `description`：一句话描述，供索引和 LLM 选择时参考。
- `type`：记忆类型，取值来自 `MEMORY_TYPES`。
- `body`：frontmatter 之后、去掉前导换行的正文，是注入对话时的实际内容。

### 2.2 `MEMORY_TYPES` 与 `CONSOLIDATE_THRESHOLD`

```python
# ottercode/context/memory.py:8-9
MEMORY_TYPES = ["user", "feedback", "project", "reference"]
CONSOLIDATE_THRESHOLD = 10
```

四种类型对应四类记忆：`user`（用户画像/偏好）、`feedback`（反馈与纠正）、`project`（项目事实，如约定、目录结构）、`reference`（参考资料）。`CONSOLIDATE_THRESHOLD = 10` 是合并子系统的触发线：记忆文件数达到 10 才考虑合并（见 3.3）。

### 2.3 `.memory/MEMORY.md` —— 索引文件

由 `_rebuild_index` 在每次写入后重建（`memory.py:83-87`），格式是一行一条的 markdown 列表：

```markdown
# Memory Index

- [用户偏好简洁回答](slug.md) — 回答尽量短，少用列表
```

这个索引文件会被注入 system prompt（见第四节），让模型每轮都「看得见」有哪些记忆存在。

### 2.4 三个子系统对应的函数

| 子系统 | 入口函数 | 触发时机 |
|--------|----------|----------|
| 选择 select | `load_memories`（内部调 `_select_filenames` + `read_memory_file`） | `make_pre_turn`，每轮 LLM 调用前 |
| 提取 extract | `extract_memories`（内部调 `write_memory_file`） | `make_post_turn`，每轮结束后 |
| 合并 consolidate | `consolidate_memories` | `make_post_turn`，提取之后 |

辅助函数：`list_memory_files`（列全部记忆+解析 frontmatter）、`read_memory_file`（按名取 body）、`read_memory_index`（读索引全文）、`_parse_frontmatter`（容错解析）、`_slug`（文件名清洗）、`_rebuild_index`（重建索引）。

## 三、核心代码讲解

### 3.1 选择 select —— 按相关性挑记忆注入

选择子系统由三步组成：列目录 → LLM 选文件名 → 读 body 拼包。

**第一步，`list_memory_files` 列出全部记忆及其 frontmatter**（`memory.py:43-52`）：

```python
# ottercode/context/memory.py:43-52
def list_memory_files() -> list[dict]:
    out = []
    for p in sorted(_memory_dir().glob("*.md")):
        if p.name == "MEMORY.md":
            continue
        meta, body = _parse_frontmatter(p.read_text(encoding="utf-8"))
        out.append({"filename": p.stem, "name": meta.get("name", p.stem),
                    "description": meta.get("description", ""),
                    "type": meta.get("type", "reference"), "body": body})
    return out
```

遍历 `.memory/*.md`，跳过索引文件 `MEMORY.md`，对每个文件解析 frontmatter，组装成 dict。`name`/`description`/`type` 缺失时分别回落到 `p.stem` / `""` / `"reference"`，容错。

**第二步，`_select_filenames` 让 LLM 从目录里挑相关文件名**（`memory.py:90-108`）：

```python
# ottercode/context/memory.py:90-108
def _select_filenames(messages, client) -> list[str]:
    recent = " ".join(str(m.get("content", "")) for m in messages[-3:])[:2000]
    catalog = "\n".join(f"{m['filename']}: {m['description']}" for m in list_memory_files())
    if not catalog:
        return []
    resp = client.create(
        [{"role": "user",
          "content": f"Pick relevant memory filenames (JSON string array) for:\n{recent}\n\nCatalog:\n{catalog}"}],
        "Return only a JSON string array.", [])
    text = ""
    for b in resp.content:
        if b.type == "text" and b.text:
            text = b.text
            break
    try:
        arr = json.loads(text)
        return [str(x) for x in arr][:5] if isinstance(arr, list) else []
    except Exception:
        return []
```

关键细节：
- `recent` 取**最近 3 条**消息的 content 拼接，并 `[:2000]` 截断（`memory.py:91`）——只拿近期上下文做相关性判断，控成本。
- `catalog` 只给 `filename: description`（`memory.py:92`），**不给 body**——目录便宜、正文贵，和 Skill Loading 的两层思路同源。
- 无记忆时 `catalog` 为空，直接返回 `[]`，**省掉一次 LLM 调用**（`memory.py:93-94`）。
- LLM 返回的文件名数组经 `json.loads` 解析，强制 `str` 化、`[:5]` 截到最多 5 条（`memory.py:106`）；任何解析异常一律返回 `[]`。

**第三步，`load_memories` 读出选中文件的 body 并打包**（`memory.py:111-125`）：

```python
# ottercode/context/memory.py:111-125
def load_memories(messages, client) -> str:
    files = list_memory_files()
    if not files:
        return ""
    selected = _select_filenames(messages, client)
    if not selected:
        return ""
    bodies = []
    for fn in selected:
        body = read_memory_file(fn)
        if body:
            bodies.append(body)
    if not bodies:
        return ""
    return f"{_RELEVANT_TAG_OPEN}\n" + "\n\n".join(bodies) + f"\n{_RELEVANT_TAG_CLOSE}"
```

注意这里又调了一次 `list_memory_files`（`memory.py:112`）做早退判断——若无任何记忆文件，直接返回空串，连 `_select_filenames` 里的 LLM 调用都省了。最终选中的 body 用 `<relevant_memories>…</relevant_memories>` 标签包成一段文本返回（`memory.py:125`），这个标签是给模型的一个结构化边界，提示「这是召回的相关记忆，不是用户本轮说的话」。

> 一个值得注意的取舍：`load_memories` 对每个选中文件名调 `read_memory_file` 重新读盘（`memory.py:120`），而不是复用第一步 `list_memory_files` 已经解析出的 `body`。这是因为 `_select_filenames` 返回的是「文件名数组」这一中间表示，解耦了「选哪些」和「读全文」两步；代价是同一批文件被读了两遍（`list_memory_files` 一次、`read_memory_file` 一次）。教学版可接受，生产版可缓存。

### 3.2 提取 extract —— 从对话抽记忆落盘

`extract_memories` 让 LLM 从最近对话里抽出值得长期记住的事实（`memory.py:128-154`）：

```python
# ottercode/context/memory.py:128-154
def extract_memories(messages, client) -> None:
    recent = messages[-10:]
    resp = client.create(
        [{"role": "user",
          "content": f"Extract durable memories from this conversation as a JSON array of "
                     f"{{name,type,description,body}}. If none, return [].\n\n"
                     + json.dumps(recent, default=str)[:8000]}],
        "Return only a JSON array.", [])
    text = ""
    for b in resp.content:
        if b.type == "text" and b.text:
            text = b.text
            break
    try:
        items = json.loads(text)
    except Exception:
        items = []
    if not isinstance(items, list):
        return
    for it in items:
        if not isinstance(it, dict):
            continue
        name = it.get("name")
        if not name:
            continue
        write_memory_file(name, it.get("type", "reference"),
                          it.get("description", ""), it.get("body", ""))
```

关键细节：
- 取**最近 10 条**消息（`memory.py:129`），比选择的 3 条窗口更长——提取需要更多上下文才能判断「什么是 durable 的」。
- `json.dumps(recent, default=str)[:8000]`（`memory.py:134`）：整个近窗序列化成 JSON 字符串再截断到 8000 字符喂给 LLM。`default=str` 兜底不可序列化对象（如工具结果的复杂结构）。
- LLM 被要求返回 `{name,type,description,body}` 的 JSON 数组，无则 `[]`。
- 解析容错层层设防：`json.loads` 失败 → `items = []`（`memory.py:142-144`）；非 list → 直接 `return`（`memory.py:145-146`）；每个元素非 dict → `continue` 跳过（`memory.py:148-149`）；缺 `name` → 跳过（`memory.py:150-152`）。
- `type` 缺失回落 `"reference"`，`description`/`body` 缺失回落空串（`memory.py:153-154`）。
- 每条合法记忆调 `write_memory_file` 落盘，落盘后会触发 `_rebuild_index` 刷新索引（见 `write_memory_file:64`）。

**`write_memory_file` 的写入与引号转义**（`memory.py:55-65`）：

```python
# ottercode/context/memory.py:55-65
def write_memory_file(name: str, mem_type: str, description: str, body: str) -> Path:
    slug = _slug(name)
    path = _memory_dir() / f"{slug}.md"
    front = ("---\n"
             f"name: {yaml.safe_dump(name, default_style='\"').strip()}\n"
             f"description: {yaml.safe_dump(description, default_style='\"').strip()}\n"
             f"type: {yaml.safe_dump(mem_type, default_style='\"').strip()}\n"
             "---\n")
    path.write_text(front + body + "\n", encoding="utf-8")
    _rebuild_index()
    return path
```

这里用 `yaml.safe_dump(value, default_style='"')` 把每个字段强制输出成**双引号标量**，而不是直接 `f"name: {name}"`。`default_style='"'` 会自动转义换行、引号、冒号等特殊字符。这是审查后修复的真 bug（见第五节）。`_slug` 清洗文件名（`memory.py:24-25`）：小写化、把非 `[a-z0-9-]` 字符替换成连字符、剥首尾连字符、空串回落 `"memory"`，保证文件名安全且可预期。

### 3.3 合并 consolidate —— 教学版的 no-op

`consolidate_memories`（`memory.py:157-162`）：

```python
# ottercode/context/memory.py:157-162
def consolidate_memories(client) -> None:
    files = list_memory_files()
    if len(files) < CONSOLIDATE_THRESHOLD:
        return
    # Minimal consolidation: leave files as-is when below threshold behavior.
    # (Full LLM merge is out of scope for this teaching implementation.)
```

阈值检查是接好了的：文件数 `< 10` 直接返回。但**即使达到阈值，函数体里也没有实际的合并逻辑**——只有注释说明「完整的 LLM 合并超出本教学实现的范围」。也就是说，当前 consolidate 是一个**结构性 no-op**：它占好了位置、接好了触发条件，把「记忆会无限增长怎么办」这根线留给了后续实现。这是教学版刻意的简化：先把 select/extract 两条主干跑通，合并留给读者。

### 3.4 make_pre_turn / make_post_turn —— 注入与提取的挂载点

两个工厂函数把三子系统缝进 agent loop 的钩子。

**`make_pre_turn`：每轮调用前注入相关记忆**（`memory.py:165-172`）：

```python
# ottercode/context/memory.py:165-172
def make_pre_turn(client):
    def pre_turn(messages):
        if not messages:
            return
        loaded = load_memories(messages, client)
        if loaded and isinstance(messages[-1].get("content"), str):
            messages[-1]["content"] = loaded + "\n\n" + messages[-1]["content"]
    return pre_turn
```

注意 `isinstance(messages[-1].get("content"), str)` 这个守卫（`memory.py:170`）：只有当最新一条消息是**纯文本 user 消息**（content 是 str）时才前置注入。如果最新消息的 content 是 list（典型如工具结果块 `tool_result`），就跳过——避免把记忆塞进一条工具结果消息里破坏结构。注入方式是在最新 user 轮内容前面拼 `loaded + "\n\n"`，让记忆和用户本轮指令处在同一条 user 消息里。

**`make_post_turn`：每轮结束后提取+合并**（`memory.py:175-182`）：

```python
# ottercode/context/memory.py:175-182
def make_post_turn(client):
    def post_turn(response, messages):
        try:
            extract_memories(messages, client)
            consolidate_memories(client)
        except Exception:
            pass
    return post_turn
```

整个 post_turn 逻辑被 `try/except Exception: pass` 包住（`memory.py:177-181`）：提取或合并任何异常都被**静默吞掉**，绝不向上抛。这是有意的——记忆系统是「锦上添花」，不能因为 LLM 抽取失败或磁盘写坏而拖垮主 agent 循环。

## 四、与 System Prompt / 上下文压缩的协作

Memory 在两个层面注入上下文，分工明确：

**1. 索引注入 system prompt（常驻、便宜）**。`prompt.py::update_context` 在组装 system prompt 时调用 `read_memory_index()`（`prompt.py:37-38`），把 `MEMORY.md` 全文塞进 context 的 `memories` 字段；`assemble_system_prompt` 再以 `Relevant memories:\n{memories}` 拼进 system（`prompt.py:15-17`）。注意这里注入的是**索引**（name + description 列表），不是正文，量级小、常驻 system，让模型每轮都知道「有哪些记忆存在」。

```python
# ottercode/context/prompt.py:34-45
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

这里也有一层 `try/except`（`prompt.py:36-40`）：memory 模块 import 或读取失败时回落到 context 里已有的 `memories`，不让 system prompt 组装崩掉。

**2. 相关正文注入 user 轮（按需、贵）**。`make_pre_turn` 调 `load_memories` 把**选中记忆的全文 body** 前置拼到最新 user 消息（`memory.py:169-171`）。这一层是按本轮对话相关性动态选择的，只有被 LLM 判定相关的几条才进对话，且包在 `<relevant_memories>` 标签里。

两层的关系：**索引常驻 system 让模型「知道有什么」，正文按需进 user 轮让模型「本轮用得上什么」**。这和 Skill Loading 的 catalog / full-body 两层架构同构——便宜的在 system 里常驻，贵的按需取。

**与 compact 的互补**。`compact.py` 的 `make_pre_turn`（`compact.py:136-145`）管的是 `messages[]` 的体积：`tool_result_budget` → `snip_compact` → `micro_compact` → 超限则 `compact_history` 摘要。它在 `cli/app.py` 里是 `pre_turns.append(...)`（`app.py:47`），而 memory 的 pre_turn 是 `pre_turns.insert(0, ...)`（`app.py:85`）。由于 `pre_turn` 的组合函数按列表顺序依次调用（`app.py:115-117`），**memory 的注入先于 compact 执行**——先把相关记忆拼进最新 user 轮，再让 compact 去管理整体体积。两者职责不重叠：compact 腾单会话空间（易失），memory 持久跨会话（落盘）。

> 挂载全貌（`cli/app.py:83-86`）：`enable_memory` 为真时，`make_pre_turn(client)` 插到 pre_turns 链首、`make_post_turn(client)` 追加到 post_turns 末尾。整个模块默认关闭（`core/config.py:23` `enable_memory: bool = False`，`config.py:37` 读 `OTTER_ENABLE_MEMORY`），不开就零开销。

## 五、关键设计决策

1. **YAML frontmatter 解析全程容错**。`_parse_frontmatter`（`memory.py:28-40`）三层设防：无开头 `---` → 返回 `({}, text)`；无闭合 `\n---` → `ValueError` 同样返回原文；`yaml.safe_load` 抛异常 → 返回原文。最后还用 `isinstance(meta, dict)` 把任何非 dict 兜成 `{}`（`memory.py:40`）。这意味着单个坏文件不会让 `list_memory_files` 整批崩溃——最多丢掉那条的 meta。

2. **写入用 `safe_dump` 强制引号转义（审查修复的真 bug）**。早期 `write_memory_file` 是 `f"---\nname: {name}\n…"`（见 commit `c628816` 的 diff），直接把 name/description 原样插进 YAML。一旦 name 或 description 里含**换行**或**冒号**，就会破坏 frontmatter 结构：换行会让字段值跨行，`_parse_frontmatter` 的 `text.index("\n---", 3)` 闭合检测仍可能命中，但 `yaml.safe_load` 解析出来的 meta 会是错乱的、甚至抛异常。修复后改用 `yaml.safe_dump(value, default_style='"')`（`memory.py:59-61`），把每个字段强制输出成双引号标量，换行变 `\n`、引号被转义，frontmatter 结构不再被内容污染。同一 commit 还给 `_parse_frontmatter` 的 `safe_load` 加了 `try/except`（`memory.py:35-38`）——之前一个畸形文件会让 `list_memory_files` 整体抛异常。这是「读端容错 + 写端规整」的成对加固。

3. **`_slug` 清洗文件名**（`memory.py:24-25`）：`re.sub(r'[^a-z0-9-]+', '-', name.lower()).strip('-') or "memory"`。先小写化，再把非 `[a-z0-9-]` 全替成连字符，剥首尾连字符，空串回落 `"memory"`。LLM 抽出来的 name 可能含任意字符（中文、空格、斜杠），这一步保证落盘文件名安全、可预期，也避免了路径注入。

4. **`make_post_turn` 异常全吞，绝不崩循环**（`memory.py:177-181`）。`extract_memories` 要调 LLM、要写盘，任一环节都可能失败；`try/except Exception: pass` 把这些隔离在记忆子系统内。注意这层是**内层静默吞**，和 loop 外层的 `try/except`（`loop.py:56-60`，会打印 `[warn]`）不同——post_turn 的异常根本到不了外层。而 `make_pre_turn` **没有**这层内层 try/except，它的异常会冒到 `loop.py:35-39` 被打印 `[warn] pre_turn hook failed` 后继续。两种策略的差异：pre_turn 失败影响本轮记忆注入，值得留个 warn；post_turn 失败只影响「下次能否记住」，对当前轮完全无感，静默更合理。

5. **JSON 解析层层容错**。`_select_filenames`（`memory.py:104-108`）和 `extract_memories`（`memory.py:141-154`）都假设 LLM 返回的是合法 JSON，但都做了兜底：解析失败分别返回 `[]` / `items=[]`，类型不符再 `return` / `continue`。LLM 输出不可信是基本前提，这里每个解包点都防住了。

6. **无记忆时省 LLM 调用**。`load_memories` 先 `list_memory_files` 判空早退（`memory.py:112-114`），`_select_filenames` 内 `catalog` 为空也早退（`memory.py:93-94`）。冷启动时 `.memory/` 还没有任何文件，这两层保证不会白白发起一次「选记忆」的 LLM 调用。

7. **合并留作扩展点**（`memory.py:157-162`）。阈值 `CONSOLIDATE_THRESHOLD = 10` 接好了，但合并体是 no-op。这是教学版的有意取舍：select/extract 是记忆系统的「收入」侧，必须先跑通；consolidate 是「支出/整理」侧，复杂度高（要去重、合并、保序），留给后续。代价是记忆会随会话累积、无限增长——索引和正文都会越来越长（见 Q7）。

## 六、面试可能问到的问题

**Q1：Memory 和上下文压缩（compact）有什么区别？**

A：维度不同。压缩（`compact.py`）管单会话**内部**的 `messages[]` 体积——`tool_result_budget` 持久化大工具结果、`snip_compact` 砍中段、`micro_compact` 抹旧工具结果、超限 `compact_history` 摘要，全是 in-process 操作，会话结束即失效。Memory（`memory.py`）管**跨会话**的持久化——把值得记的事实落到 `.memory/*.md`，下次会话开局由 `make_pre_turn` 重新注入。两者在 `pre_turns` 链里是前后关系：memory 的 `insert(0,...)`（`app.py:85`）先注入相关记忆到 user 轮，compact 的 `append(...)`（`app.py:47`）再管体积。一句话：**compact 腾单会话空间（易失），memory 持久跨会话（落盘）**。

**Q2：三个子系统各自的职责是什么？**

A：选择（select）决定「本轮该带哪些记忆进对话」：`_select_filenames` 把最近 3 条消息 + 记忆目录喂给 LLM，让它返回相关文件名 JSON 数组，`load_memories` 再读出这些文件的 body 包进 `<relevant_memories>` 注入最新 user 轮（`memory.py:90-125`）。提取（extract）决定「这轮对话有哪些值得长期记」：`extract_memories` 取最近 10 条消息让 LLM 抽 `{name,type,description,body}` 数组，逐条 `write_memory_file` 落盘（`memory.py:128-154`）。合并（consolidate）决定「记忆多了怎么去重整合」：超 `CONSOLIDATE_THRESHOLD=10` 触发，当前是教学版 no-op（`memory.py:157-162`）。三者由 `make_pre_turn`（选择）和 `make_post_turn`（提取+合并）挂进 loop 钩子。

**Q3：记忆存 markdown 文件而不是数据库，权衡是什么？**

A：换的是「可读可调试」对「并发与规模」。文件的好处：纯文本，人能直接 `cat .memory/xxx.md` 看记忆、改记忆、删记忆，git 可追踪，零依赖；frontmatter + body 既是数据又是文档。代价：无事务、无索引、无并发控制——`write_memory_file` 直接 `path.write_text` 覆盖（`memory.py:63`），两个会话同时写同名 slug 会互相覆盖；`list_memory_files` 每次全量 glob + 解析所有文件（`memory.py:45-48`），记忆多了扫描成本线性增长。教学/单用户场景这点规模无所谓；多 agent 并发或记忆上千条时，文件方案就该换成 SQLite 这类带索引和事务的存储。 OtterCode 选文件是刻意的「可读性优先」。

**Q4：让 LLM 自己选记忆，选错了怎么办？**

A：会选错，而且无法根治，但有几层缓解。第一，选择是基于 `description` 而非全文（`_select_filenames` 的 catalog 只给 `filename: description`，`memory.py:92`），description 写得好坏直接决定召回质量——这把负担转嫁给了提取阶段：`extract_memories` 必须给每条记忆写出能区分的 description。第二，有 `[:5]` 上限（`memory.py:106`），就算 LLM 选多了也截断，控成本。第三，选错了的后果是有界的：漏选 = 该用的没用（本轮可能答得差，但下次提取还可能补上）；多选 = 多塞几条 body 进 user 轮（浪费 token，但不致错）。第四，真正激进的方案是上向量检索（embedding 召回），OtterCode 用 LLM 选是因为记忆量小、且 LLM 能理解「相关性」语义比关键词匹配强——这是「贵但准」对「便宜但粗」的取舍。

**Q5：frontmatter 为什么用 YAML 而不是 JSON 或纯 markdown 元信息？**

A：YAML frontmatter 是 markdown 生态的事实标准（Hugo/Jekyll/Skill Loading 都这么干），人可读、可手编、和 body 同处一个文件。比 JSON 强的是 YAML 支持无引号标量、注释，写起来不像数据更像文档；比纯 markdown 元信息强的是有明确的 `---` 边界，能和 body 干净分离，`_parse_frontmatter` 靠 `text.index("\n---", 3)` 就能切（`memory.py:32`）。代价是 YAML 解析比 JSON 容易出意外（缩进、特殊字符），所以 OtterCode 在**写端**用 `yaml.safe_dump(default_style='"')` 强制双引号标量（`memory.py:59-61`）、**读端**用 `try/except + safe_load` 容错（`memory.py:35-38`）——用规整写入换解析稳定。这也是 commit `c628816` 修的真 bug：之前 `f"name: {name}"` 直插，name 含换行就炸。

**Q6：提取失败（LLM 返回乱码、磁盘写不了）怎么办？**

A：不会影响主循环。`make_post_turn` 把 `extract_memories` + `consolidate_memories` 整个包在 `try/except Exception: pass` 里（`memory.py:177-181`），任何异常静默吞掉。具体到 `extract_memories` 内部：`json.loads` 失败 → `items = []`（`memory.py:142-144`）；非 list → `return`（`memory.py:145-146`）；元素非 dict 或缺 name → `continue` 跳过（`memory.py:148-152`）。所以「LLM 返回乱码」最多是这轮没抽出记忆，下一轮还能再抽。「磁盘写不了」会在 `write_memory_file` 抛异常，被外层 `try/except` 接住。记忆是锦上添花，绝不能因为它拖垮 agent 主流程——这是 post_turn 用 `pass` 而非 `raise` 的根本理由。

**Q7：记忆会无限增长吗？consolidate 是 no-op 的话怎么办？**

A：会，当前实现确实只增不减。每轮 `make_post_turn` 都调 `extract_memories`，LLM 只要觉得有 durable 事实就 `write_memory_file` 新建文件（`memory.py:153-154`），而 `consolidate_memories` 是 no-op（`memory.py:157-162`）。增长的后果有三：一是 `.memory/` 文件越来越多；二是 `MEMORY.md` 索引越来越长，常驻 system prompt 的 `read_memory_index` 注入（`prompt.py:38`）持续膨胀；三是 `list_memory_files` 每次全量扫描+解析的 IO 线性增长。`CONSOLIDATE_THRESHOLD=10` 是预留的触发线，但合并体没实现。教学版靠「会话量小」兜底；真要上线，consolidate 必须实现 LLM 合并（把多条相关记忆合并成一条、删冗余），或改用向量库 + 容量上限 + LRU 淘汰。这是当前模块最大的 known-gap。

**Q8：Memory 和 RAG（检索增强生成）是什么关系？**

A：同源但不同场景。RAG 是「检索外部知识库增强生成」，典型是 chunk 文档 + embedding 召回 + 拼进 prompt，知识是**静态的、外部的、大规模的**。Memory 是「检索 agent 自身历史经验」，知识是**动态累积的、个人的、小规模的**。OtterCode 的 Memory 用的是「LLM 当检索器」而非向量检索——`_select_filenames` 让 LLM 看 description 目录选文件名（`memory.py:90-108`），这本质是 RAG 的「retrieve」步骤换了个实现：小规模记忆库（几十条）下，LLM 读目录选比建索引+embedding 更简单且语义更准。可以理解为 **Memory = 小规模、写时增量的个人 RAG**。如果记忆规模上去，自然的演进路径就是把 `_select_filenames` 的 LLM 选择换成 embedding 召回，body 存储 markdown 不变——select 子系统是这个替换点。
