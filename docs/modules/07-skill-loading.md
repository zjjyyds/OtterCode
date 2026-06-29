# 07 · Skill Loading —— 技能按需加载

> 一句话定位：技能先列目录(便宜)，用到时再 load_skill 展开(贵)。不全塞 prompt。

## 一、整体架构定位

Skill Loading 解决的核心问题是"知识前置塞满 prompt"。

一个完整的技能（SKILL.md 正文）动辄上千 token，如果把所有技能正文都塞进 system prompt，会出现两个浪费：一是绝大多数技能在一次对话里根本用不到，token 却每轮都在烧；二是 system prompt 膨胀会稀释模型对真正关键指令的注意力。

OtterCode 的做法是把技能拆成**两层**：

- **Catalog 层（便宜）**：每个技能只取一行 `name + description`，拼成一个 markdown 列表，常驻 system prompt。模型由此知道"有哪些技能可用"。
- **Full body 层（贵）**：技能的完整正文留在 registry 里，只有当模型主动调用 `load_skill` 工具时才按 name 取出注入到对话中。

决策权交给模型自己：它看 catalog 判断"这次任务要不要展开某个技能"，需要细节时再 load。这本质上是把"知识检索"从静态拼装变成按需调用，和 RAG 的思路同源，只不过检索粒度是"整个技能文件"而非 chunk。

## 二、核心数据结构

### 2.1 SkillRegistry

技能注册表的全部状态就是一个 dict（`ottercode/planning/skills.py:24-26`）：

```python
class SkillRegistry:
    def __init__(self):
        self.skills: dict[str, dict] = {}
```

每个 value 是 `{"name", "description", "content"}` 三元组（`skills.py:40`）。`name`/`description` 服务 catalog 层，`content` 服务 full body 层。

### 2.2 SKILL.md 文件格式

每个技能是 `skills/` 下的一个子目录，目录里放一个 `SKILL.md`，由 YAML frontmatter + markdown 正文组成：

```markdown
---
name: my-skill
description: 一句话说明这个技能做什么
---

这里是完整的技能正文，可能很长……
```

frontmatter 字段：`name`（技能名，缺失时回落到目录名）、`description`（一句话描述，缺失时回落到正文第一行）。

### 2.3 skills_dir_default

技能根目录由工作目录决定（`skills.py:8-9`）：

```python
def skills_dir_default() -> Path:
    return workdir() / "skills"
```

即 `<workdir>/skills/`，每个直接子目录是一个技能候选。

## 三、核心代码讲解

### 3.1 scan —— 启动期一次性扫描

`scan` 遍历 `skills/` 下的**直接子目录**，找 `SKILL.md`，解析后填进 registry（`skills.py:28-40`）：

```python
def scan(self, skills_dir: Path) -> None:
    skills_dir = Path(skills_dir)
    if not skills_dir.is_dir():
        return
    for d in skills_dir.iterdir():
        manifest = d / "SKILL.md"
        if not manifest.is_file():
            continue
        raw = manifest.read_text(encoding="utf-8")
        meta, body = _parse_frontmatter(raw)
        name = meta.get("name", d.name)
        desc = meta.get("description", raw.split("\n")[0].lstrip("#").strip())
        self.skills[name] = {"name": name, "description": desc, "content": body}
```

关键细节：

- `iterdir()` 只看直接子目录，不递归（`skills.py:32`）。没有 `SKILL.md` 的子目录被 `continue` 跳过（`skills.py:34-35`），容错。
- `name` 缺失回落到目录名 `d.name`（`skills.py:38`）；`description` 缺失回落到正文首行并去掉 `#` 前缀（`skills.py:39`）。这意味着即使一个 SKILL.md 完全没写 frontmatter，只要目录存在、首行是标题，也能进 catalog。
- `scan` 在应用启动时**只调用一次**：`cli/app.py:37-38` 处 `skill_reg = SkillRegistry(); skill_reg.scan(skills_dir_default())`，且整段被 `if config.enable_planning:` 门控（`cli/app.py:27`）。之后所有查询都走内存 dict，不再碰磁盘。

### 3.2 _parse_frontmatter —— 容错的 frontmatter 解析

`skills.py:12-21`：

```python
def _parse_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    try:
        end = text.index("\n---", 3)
    except ValueError:
        return {}, text
    meta = yaml.safe_load(text[3:end]) or {}
    body = text[end + 4:].lstrip("\n")
    return meta if isinstance(meta, dict) else {}, body
```

容错点有三处：

1. **没有开头 `---`**：直接返回 `({}, text)`，把整篇当正文（`skills.py:13-14`）。
2. **没有闭合 `\n---`**：`index` 抛 `ValueError`，同样返回原文（`skills.py:16-18`）。
3. **YAML 解析出非 dict**（如纯标量、列表、或空）：`yaml.safe_load(...) or {}` 先把 `None` 兜成 `{}`，最后一行 `isinstance(meta, dict)` 再把任何非 dict 兜成 `{}`（`skills.py:19,21`）。正文 `body` 照常返回。

也就是说，frontmatter 写坏了不会让整个技能加载失败，最多是丢掉 meta、回落到目录名/首行。

### 3.3 list_catalog —— 注入 system 的目录

`skills.py:42-46`：

```python
def list_catalog(self) -> str:
    if not self.skills:
        return "(no skills available)"
    lines = [f"- **{s['name']}**: {s['description']}" for s in self.skills.values()]
    return "\n".join(lines)
```

输出是一行一个技能的 markdown 列表。这段文本被拼进 system prompt（`cli/app.py:41-42`）：

```python
system_parts.append("Skills available:\n" + skill_reg.list_catalog() +
                    "\nUse load_skill for full details.")
```

注意它追加的是 `system_parts`，即**system prompt 一次性构建**，不是每条 user message 都重拼。

### 3.4 load —— 按 name 取正文

`skills.py:48-52`：

```python
def load(self, name: str) -> str:
    skill = self.skills.get(name)
    if not skill:
        return f"Skill not found: {name}"
    return skill["content"]
```

注意 `name` **只用作 dict key 查找**，不参与任何路径拼接，也不打开任何文件。找不到就返回一段提示文本。

### 3.5 load_skill_spec —— 把 load 包成工具

`skills.py:55-63`：

```python
def load_skill_spec(reg: SkillRegistry) -> ToolSpec:
    return ToolSpec(
        "load_skill",
        "Load the full content of a skill by name.",
        {"type": "object",
         "properties": {"name": {"type": "string"}},
         "required": ["name"]},
        lambda name: ToolResult(reg.load(name)),
    )
```

工具名 `load_skill`，单参数 `name`（string，必填），执行体是个闭包 `lambda name: ToolResult(reg.load(name))`，捕获了启动期创建的 `reg`。这个工具在 `cli/app.py:40` 注册进全局 tool registry，模型即可像调普通工具一样调用它。

## 四、两层加载的经济性

把 catalog 和 full body 分开，本质是一次 token 预算的分层投资。

- **Catalog 层**：`list_catalog` 每个技能只贡献一行 `- **name**: description`（`skills.py:45`）。假设一行约 15-20 token，10 个技能大概 150-200 token 量级（具体随 description 长度浮动），常驻 system。这笔开销每轮对话都付，但很便宜。
- **Full body 层**：一个完整 SKILL.md 正文可能上千 token。它只在模型调用 `load_skill` 时才进入对话，且只取那一个技能。

对比"全塞 prompt"：若 10 个技能平均正文 1500 token，全塞就是 15000 token 永驻 system，而一次普通任务可能只用到 1 个。按需加载把这部分固定成本转成"用到才付"的边际成本。

更深一层：system prompt 里的内容每轮都要被模型重新 attending，越长越容易稀释关键指令。catalog 只给"目录索引"，让模型把注意力留给任务本身和真正展开的技能正文。

## 五、关键设计决策

1. **按 name 查找，无路径遍历（安全）**。`load` 用 `self.skills.get(name)`（`skills.py:49`），`name` 是 dict key 不是文件路径。即使模型传入 `../../etc/passwd` 这类串，也只会 miss、返回 `"Skill not found"`，不会触发任何文件读。可加载的技能集合在 `scan` 阶段就被冻结成 dict 的 key 集合。

2. **frontmatter 解析全程容错**。开头的 `---`、闭合的 `\n---`、YAML 类型，三层任一不满足都回落到 `({}, text)`（`skills.py:13-18,21`），不会让单个坏文件影响整批扫描。

3. **scan 启动一次，之后纯内存**。`scan` 在 `cli/app.py:38` 启动期跑完，registry 之后只被 `load`（dict get）和 `list_catalog`（dict 遍历）读取。运行期无磁盘 IO，查询是 O(1)。

4. **catalog 注入 system，而非每次 user**。catalog 拼进 `system_parts`（`cli/app.py:41`），随 system prompt 一次构建。这样既保证模型每轮都"看得见"技能目录，又避免每轮 user message 重复拼装的开销，也利于 prompt caching 命中。

5. **name/description 双回落**。`name` 回落目录名、`description` 回落正文首行去 `#`（`skills.py:38-39`），降低技能作者写 frontmatter 的强制要求——不写也能进目录。

6. **整模块受 `enable_planning` 门控**。`cli/app.py:27` 的 `if config.enable_planning:` 把 SkillRegistry、scan、load_skill 注册、catalog 注入一揽子包起来，关闭规划能力时技能系统完全不加载，零开销。

## 六、面试可能问到的问题

**Q1：为什么要按需加载技能，而不是一开始就把所有技能塞进 prompt？**

A：两个原因。一是 token 经济：技能正文动辄上千 token，N 个技能全塞就是 N×千级 token 永驻 system，而单次任务往往只用 1 个，浪费且每轮都付。二是注意力稀释：system prompt 越长，模型对真正关键指令的响应越容易被摊薄。OtterCode 把每个技能拆成 catalog（一行 name+description，常驻）和 full body（正文，按需 load），把固定成本转成用到才付的边际成本，决策权交给模型看 catalog 自行判断。

**Q2：catalog 和 full body 在 token 经济上具体怎么算？**

A：catalog 由 `list_catalog` 生成（`skills.py:45`），每技能一行 `- **name**: description`，量级约十几到几十 token/行，N 个技能就是 N 行常驻 system。full body 是 SKILL.md 正文，只在 `load`（`skills.py:48-52`）被调用时返回那一个技能的 content。所以总开销 ≈ N×(一行 catalog) + k×(一个正文)，其中 k 是本次对话实际展开的技能数，通常 k≪N。全塞 prompt 则是 N×(一个正文) 永驻，差距随 N 线性放大。

**Q3：技能（skill）和工具（tool）有什么区别？**

A：工具是"模型可调用的动作"，有副作用、有返回值，走 ToolSpec 注册和函数调用协议；技能是"模型可加载的知识/流程说明"，本质是一段 markdown 文本，无副作用。在 OtterCode 里两者通过 `load_skill` 这个工具桥接：`load_skill` 本身是个工具（`skills.py:55-63`，注册于 `cli/app.py:40`），但它返回的不是计算结果，而是某个技能的正文文本——相当于"用工具调用去做知识检索"。换句话说，技能是内容，工具是取内容的手段。

**Q4：模型怎么知道有哪些技能可用？**

A：通过 catalog。启动期 `scan` 扫描后，`list_catalog` 把所有技能的 name+description 拼成 markdown 列表，追加进 `system_parts`（`cli/app.py:41-42`），并附一句 `Use load_skill for full details.`。模型每轮都看得到这份目录，需要某技能细节时调 `load_skill(name)` 取正文。

**Q5：load_skill 安全吗？会不会有路径遍历？**

A：不会。`load` 的实现是 `self.skills.get(name)`（`skills.py:49`），`name` 只作 dict key，全程不参与路径拼接、不打开文件。可加载的技能集合在 `scan` 阶段就被冻结成 dict 的 key 集合，运行期不可变。即便模型传入 `"../../etc/passwd"` 这类串，也只是 dict miss、返回 `"Skill not found: ..."`（`skills.py:51`），没有文件系统副作用。

**Q6：技能和 Memory 模块怎么区分？**

A：定位不同。技能是"主动可调用的操作手册"——模型看 catalog 决定要不要 load，load 后照着正文执行流程，是 pull 模型。Memory 通常是"被动注入的上下文记忆"（事实、偏好、历史），随 prompt 注入，模型不一定主动请求。在 OtterCode 里技能走 `SkillRegistry` + `load_skill` 工具，强调"按名展开一段固定文档"；Memory 更偏"跨会话的状态持久化与召回"。一个是 procedural knowledge（怎么做），一个是 declarative memory（是什么/发生过什么）。

**Q7：frontmatter 解析失败会怎样？**

A：三层容错，不会让加载崩溃。没有开头 `---`、没有闭合 `\n---`、或 YAML 解析出非 dict，`_parse_frontmatter` 都会回落到 `({}, text)`（`skills.py:13-18,21`），把整篇当正文。然后在 `scan` 里 `name` 回落目录名、`description` 回落正文首行去 `#`（`skills.py:38-39`）。最坏情况是丢掉 meta、用目录名当技能名、用首行当描述，技能仍可被列出和加载。

**Q8：技能能在运行时动态添加吗？**

A：当前实现不支持热加载。`scan` 只在启动期 `cli/app.py:38` 调用一次，之后 registry 是纯内存 dict，且 `load`/`list_catalog` 都只读不写。运行期新增 SKILL.md 不会被发现。如果要支持动态添加，需要显式重新 `scan` 或给 registry 加 `register(name, entry)` 方法并同步刷新 catalog——但那会带来 system prompt 变更（catalog 在 system 里已固定），需要权衡是否重建 system。当前设计是有意为之的"启动冻结"：换取运行期 O(1) 查询和无 IO。
