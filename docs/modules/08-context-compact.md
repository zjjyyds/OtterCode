# 08 · Context Compact —— 四层上下文压缩

> 一句话定位：上下文总会满。四层压缩策略(便宜的先跑贵的后跑)防止历史淹没。

## 一、整体架构定位

Context Compact 解决的核心问题是「长会话 context 爆炸」。Agent loop 每一轮都会把累积的 `messages` 整包发给 LLM，而 `messages` 单调增长——用户消息、assistant 回复、尤其 tool_result（文件全文、命令输出）会迅速把上下文撑到模型的窗口上限。一旦超限，API 直接拒绝（`prompt_too_long`），会话就卡死。

OtterCode 的做法是把压缩拆成**四层**，从便宜到贵依次尝试，贵的层只在前面的层压不下来时才动用：

- **L1 snip（最便宜，无损）**：消息条数太多时，保留头部 3 条 + 尾部，中段用 `[snipped N messages]` 占位。只裁条数，不改任何消息内容。
- **L2 micro（便宜，有损）**：保留最近 `KEEP_RECENT` 个 tool_result 原文，老的、>120 字符的 tool_result 替换成固定占位符。针对「数量多但单个不大」的老结果。
- **L3 budget（中等，有损但可回查）**：当 tool_result 总体积超 `max_bytes` 时，把最大的几个、单个超 `PERSIST_THRESHOLD` 的结果**落盘**到 `.task_outputs/`，原位替换成带路径的预览。针对「少数巨型结果」。
- **L4 history（最贵，有损，调 LLM）**：前三层跑完仍超 `CONTEXT_LIMIT` 时，写一份 transcript 落盘，再调一次 LLM 把整段历史总结成一条 `[Compacted]` 消息。

`make_pre_turn` 把这四层组装成一条管线，在 agent loop **每一轮 turn 开始前**跑一次（`compact.py:136-145`）。这样模型每轮拿到的都是已经被压缩过的、体积受控的 `messages`，而不是无限增长的历史。

## 二、核心数据结构

模块全部状态就是几个模块级常量加一组纯函数（`ottercode/context/compact.py`）。

### 2.1 常量（`compact.py:6-9`）

```python
CONTEXT_LIMIT = 50000        # L4 的触发阈值：estimate_size 超过它就调 LLM 总结
PERSIST_THRESHOLD = 30000    # L3 的单条阈值：单个 tool_result 超过它才落盘
KEEP_RECENT = 3              # L2 保留最近几个 tool_result 原文
COMPACT_PLACEHOLDER = "[Earlier tool result compacted. Re-run if needed.]"
```

四个常量各管一层：`CONTEXT_LIMIT` 驱动 L4，`PERSIST_THRESHOLD` 驱动 L3，`KEEP_RECENT` 驱动 L2，`COMPACT_PLACEHOLDER` 是 L2 替换后留下的文本。L1 snip 的阈值是函数参数 `max_messages=50`（`compact.py:41`），不是模块常量。

### 2.2 体积估算 `estimate_size`（`compact.py:12-16`）

```python
def estimate_size(messages) -> int:
    try:
        return len(json.dumps(messages, default=str))
    except Exception:
        return sum(len(str(m)) for m in messages)
```

把 `messages` 序列化成 JSON 字符串取长度，作为「上下文体积」的近似。这不是 token 数（那要过 tokenizer），而是字节数级别的近似——对「要不要触发 L4」这种阈值判断够用，且零依赖、O(n) 便宜。`default=str` 兜底序列化非 JSON 原生对象，失败时退化为 `sum(len(str(m)))`。注意它只读不改，不需要深拷贝。

### 2.3 配对检测小工具（`compact.py:19-38`）

```python
def _is_tool_result_message(msg) -> bool: ...   # content 里有没有 tool_result block
def _has_tool_use(msg) -> bool: ...             # content 里有没有 tool_use block
def _collect_tool_results(messages): ...        # 收集所有 (i, j, block) 三元组
```

`_collect_tool_results` 遍历所有消息，把每个 tool_result block 连同它所在的 `(消息索引 i, block 索引 j)` 收集出来（`compact.py:31-38`）。L2 和 L3 都靠它定位要处理的结果。

### 2.4 四层函数与管线

| 层 | 函数 | 行号 | 是否调 LLM | 是否落盘 |
|---|---|---|---|---|
| L1 | `snip_compact` | `compact.py:41-64` | 否 | 否 |
| L2 | `micro_compact` | `compact.py:67-77` | 否 | 否 |
| L3 | `tool_result_budget` | `compact.py:80-101` | 否 | 是 |
| L4 | `compact_history` | `compact.py:104-119` | 是 | 是（transcript） |
| 应急 | `reactive_compact` | `compact.py:122-123` | 是 | 是 |
| 管线 | `make_pre_turn` | `compact.py:136-145` | — | — |

`reactive_compact` 只是 `compact_history` 的别名（`compact.py:122-123`），语义上是「已经撞墙了」的应急通道（见 Q6）。另外 `compact_spec()`（`compact.py:126-133`）注册了一个名为 `compact` 的工具，但其 handler 直接返回 `"[use pre_turn compaction]"`——它是个**占位提示**，告诉模型压缩由 pre_turn 管线自动处理，不需要模型手动调用。

## 三、核心代码讲解

### 3.1 L1 `snip_compact`：head + tail 裁剪（`compact.py:41-64`）

```python
def snip_compact(messages, max_messages=50) -> list:
    if len(messages) <= max_messages:
        return list(messages)
    head = 3
    tail = max_messages - head - 1
    head_end = head
    tail_start = len(messages) - tail
    # ... 配对感知调整（见第四节）...
    snipped = tail_start - head_end
    return (list(messages[:head_end]) +
            [{"role": "user", "content": f"[snipped {snipped} messages]"}] +
            list(messages[tail_start:]))
```

消息数 ≤50 直接返回浅拷贝；否则保留**头 3 条**（系统/开场/首个 assistant，定调信息）+ **尾 47 条**（最近的工作上下文），中间塞一条 `[snipped N messages]` 的 user 消息作为「这里被裁了 N 条」的锚点。L1 完全无损——不修改任何保留下来的消息内容，只动条数。配对感知调整见第四节。

### 3.2 L2 `micro_compact`：老 tool_result 占位（`compact.py:67-77`）

```python
def micro_compact(messages, keep_recent=KEEP_RECENT) -> list:
    results = _collect_tool_results(messages)
    if len(results) <= keep_recent:
        return list(messages)
    to_compact = results[:-keep_recent]
    out = [json.loads(json.dumps(m, default=str)) for m in messages]   # 深拷贝
    for i, j, _ in to_compact:
        content = out[i]["content"][j].get("content", "")
        if isinstance(content, str) and len(content) > 120:
            out[i]["content"][j]["content"] = COMPACT_PLACEHOLDER
    return out
```

收集所有 tool_result，保留**最近 `KEEP_RECENT=3` 个**原文（`results[:-keep_recent]` 即除最后 3 个之外的都压），其余的若内容 >120 字符就替换成 `COMPACT_PLACEHOLDER`。两个关键点：

1. **深拷贝防污染**：`out = [json.loads(json.dumps(...)) for m in messages]`（`compact.py:72`）先做一份深拷贝再改 `out`，绝不原地改 `messages`。原因见 Q7。
2. **只动「老的」**：最近 3 个 tool_result 通常是当前子任务的产物，模型马上要引用，必须留原文；老的已被对话语义覆盖，可以丢。120 字符的阈值过滤掉短结果（短结果本身不占多少空间，替换没意义）。

### 3.3 L3 `tool_result_budget`：超大结果落盘（`compact.py:80-101`）

```python
def tool_result_budget(messages, max_bytes=200_000) -> list:
    results = _collect_tool_results(messages)
    total = sum(len(str(b.get("content", ""))) for _, _, b in results)
    if total <= max_bytes:
        return list(messages)
    out_dir = workdir() / ".task_outputs" / "tool-results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = [json.loads(json.dumps(m, default=str)) for m in messages]
    for i, j, b in sorted(results, key=lambda t: -len(str(t[2].get("content", "")))):
        if total <= max_bytes:
            break
        content = b.get("content", "")
        size = len(str(content))
        if size > PERSIST_THRESHOLD:
            tid = b.get("tool_use_id", "unknown")
            p = out_dir / f"{tid}.txt"
            p.write_text(str(content), encoding="utf-8")
            preview = str(content)[:2000]
            out[i]["content"][j]["content"] = (
                f"<persisted-output path={p}>\n{preview}\n</persisted-output>")
            total -= (size - len(out[i]["content"][j]["content"]))
    return out
```

只有当 tool_result **总体积超 `max_bytes=200_000`** 才触发（`compact.py:82-84`）。触发后按**单条体积从大到小**排序处理（`compact.py:88`），优先压最胖的几个，压到 `total ≤ max_bytes` 就停（贪心）。单条必须同时 >`PERSIST_THRESHOLD=30_000` 才落盘（`compact.py:93`），写成 `.task_outputs/tool-results/{tool_use_id}.txt`，原位替换成 `<persisted-output path=...>` + 2000 字符预览（`compact.py:96-99`）。原文落在磁盘没丢，模型从预览里能看到开头、需要全文时按 path 去读。和 L2 的本质区别见 Q4。

### 3.4 L4 `compact_history`：LLM 总结（`compact.py:104-119`）

```python
def compact_history(messages, client) -> list:
    transcript_dir = workdir() / ".transcripts"
    transcript_dir.mkdir(parents=True, exist_ok=True)
    (transcript_dir / f"transcript_{int(time.time())}.jsonl").write_text(
        "\n".join(json.dumps(m, default=str) for m in messages), encoding="utf-8")
    blob = json.dumps(messages, default=str)[:80000]
    summary = client.create(
        [{"role": "user", "content": f"Summarize this conversation, keeping key decisions and file paths:\n{blob}"}],
        "You summarize agent conversations concisely.", [])
    text = ""
    for b in summary.content:
        if b.type == "text" and b.text:
            text = b.text
            break
    return [{"role": "user", "content": f"[Compacted]\n\n{text}"}]
```

三步：(1) 把整段 `messages` 以 jsonl 写到 `.transcripts/transcript_{时间戳}.jsonl` 落盘留底（`compact.py:106-109`），原始证据可回查；(2) 取序列化后前 80000 字符作为 `blob`（`compact.py:110`，截断防止总结请求本身过大），调一次 `client.create` 让 LLM 总结，system 指令要求「保留关键决策和文件路径」（`compact.py:111-113`）；(3) 从返回里取第一段 text，包成一条 `[Compacted]` 的 user 消息返回（`compact.py:114-119`）。返回的是**单条消息**而非消息列表——整段历史被压缩成一条总结，对话从此「重新开始」。

### 3.5 `make_pre_turn`：组装管线（`compact.py:136-145`）

```python
def make_pre_turn(client, enabled: bool = True):
    def pre_turn(messages):
        if not enabled:
            return
        messages[:] = tool_result_budget(messages)   # L3
        messages[:] = snip_compact(messages)          # L1
        messages[:] = micro_compact(messages)         # L2
        if estimate_size(messages) > CONTEXT_LIMIT:   # 条件 L4
            messages[:] = compact_history(messages, client)
    return pre_turn
```

返回一个闭包 `pre_turn`，agent loop 每轮 turn 前调用它。执行顺序是 **L3 → L1 → L2 →（条件）L4**，注意 L3 排在最前面（见 Q4/Q1 的解释）。两个细节：

- `messages[:] = ...` 是**原地替换内容**而非 `messages = ...` 重绑定。这样 caller（agent loop）持有的引用能看到压缩后的列表，闭包通过 mutate 而非 return 来生效（`pre_turn` 没有 return 值）。
- `enabled: bool` 开关（`compact.py:138-139`）允许测试/调试时整体关掉压缩，`pre_turn` 变 no-op。

L4 是有条件的：前三层跑完再 `estimate_size` 一次，只有仍超 `CONTEXT_LIMIT=50000` 才调 LLM（`compact.py:143-144`）。这是「便宜先跑贵后跑」的最终体现——能用便宜手段压下来就绝不动用 LLM。

## 四、tool_use/tool_result 配对保护

这是 `snip_compact` 里最值得讲的一段，也是审查时重点盯的真 bug 修复点。代码注释本身就把问题描述得很清楚（`compact.py:48-59`）。

### 4.1 孤儿问题从哪来

Anthropic Messages API 有条硬约束：每个 `tool_use` block 必须有一个按 `tool_use_id` 配对的 `tool_result` block，且 `tool_result` 不能脱离它的 `tool_use` 单独存在。`tool_use` 在 assistant 消息里，对应的 `tool_result` 在紧随其后的 user 消息里——二者是**跨消息的配对**。

盲切（直接 `messages[:3] + messages[-47:]`）会在切边界上撕开这种配对：

- **tail 侧孤儿 tool_result**：tail 的第一条是某个 user 的 tool_result 消息，但它的 tool_use 在被裁掉的中段 assistant 消息里。这条 tool_result 成了孤儿——没有 tool_use 锚点，API 校验阶段直接 400（`tool_result without corresponding tool_use` 之类）。
- **head 侧孤儿 tool_use**：head 的最后一条是 assistant 的 tool_use，但它的 tool_result 在被裁掉的中段。同样是孤儿，API 拒绝。

### 4.2 tail 侧修复：while 左移（`compact.py:53-54`）

```python
while tail_start > head_end and _is_tool_result_message(messages[tail_start]):
    tail_start -= 1
```

`tail_start` 是 tail 的起点索引，**左移（递减）会让 tail 变长**，把更多消息纳入 tail。循环条件是「当前 tail 起点是 tool_result 消息」——若是，就左移一位。效果：

- 若 tail 起点是一条孤儿 tool_result，左移一位后 tail 起点变成它前一条（即承载 tool_use 的 assistant turn），该 tool_use 被纳入 tail，配对恢复。
- 若 assistant 一次 turn 发了多个并行 tool_call，会产生**连续多条** tool_result user 消息。while 循环会一路左移越过这一整串 tool_result，直到落在它们共同的 tool_use assistant turn 上（注释 `compact.py:50-52` 明确说「decrementing past all of them before landing on the tool_use」）。这是为什么用 `while` 而不是 `if`。

### 4.3 head 侧修复：单次 if（`compact.py:59-60`）

```python
if head_end > 1 and _has_tool_use(messages[head_end - 1]):
    head_end -= 1
```

检查 head 的最后一条（`messages[head_end - 1]`）是否含 tool_use；若是，说明它的 tool_result 落进了中段，左移 `head_end` 把这条 tool_use 也丢进中段——孤儿 tool_use 被一起裁掉，配对不再断裂。

注意 head 侧用**单次 `if`** 而 tail 侧用 `while`：head 固定只有 3 条，边界上最多碰一个 tool_use，不存在「连续一串」的场景；tail 侧则必须处理多 tool_result 连串。这是两边循环形式不对称的现实原因。

### 4.4 为什么这是真 bug

孤儿 tool_result 不是「压缩质量下降」这种软问题，而是**让 API 直接拒绝整包请求**的硬故障——一旦触发，agent loop 这一轮根本发不出去。盲切实现下，只要某次裁剪恰好把 tool_use/tool_result 配对切散（在长会话里几乎必然发生），会话就卡死。配对感知调整用很小的代价（边界上几个索引的微调）消除了这类硬故障，是典型的「正确性优先于压缩率」的修复。

## 五、关键设计决策

1. **便宜先跑，贵后跑（经济性）**。L1/L2/L3 都不调 LLM（纯内存/磁盘操作），L4 才调 LLM 且有条件触发（`compact.py:143-144`）。能用便宜手段压到阈值以下就绝不上 LLM——LLM 总结既花钱又加延迟还丢信息。注意「便宜先跑」是**按是否调 LLM** 分层，不是严格按 L1<L2<L3 的执行顺序：实际 `make_pre_turn` 里 L3 排在 L1/L2 之前，是因为 L3 必须在 L2 把巨结果替换成占位符**之前**看到原始内容去落盘（见 Q4），这是数据可见性的正确性约束，不是成本排序。

2. **深拷贝防输入污染**。L2 和 L3 都用 `json.loads(json.dumps(...))` 深拷贝后再改（`compact.py:72, 87`），绝不原地改 `messages`。`messages` 是 agent loop 的核心状态，原地改会永久丢失原始 tool_result，让后续的 reactive_compact、回查、并发/重试路径都拿不到原文（见 Q7）。

3. **L4 才调 LLM，且把原文落盘**。LLM 总结是有损的，所以 `compact_history` 先把整段 `messages` 写成 `.transcripts/transcript_*.jsonl`（`compact.py:108-109`）留底，再总结。损失是「模型当下看不到逐字原文」，但原文没真丢，需要时能回查。

4. **reactive_compact 应急通道**。pre_turn 里的 L4 是**预防性**的（turn 前检查体积），`reactive_compact` 是**响应性**的——当运行时撞到 `prompt_too_long` 等错误，上层调它做一次硬总结救场（`compact.py:122-123`）。两者底层都是 `compact_history`，区别只在触发时机（见 Q6）。

5. **persist 到磁盘可回查**。L3 落 `.task_outputs/tool-results/`（`compact.py:85`），L4 落 `.transcripts/`（`compact.py:106`）。压缩不是黑盒丢弃，重要产物都留在工作目录里，grep / 读取都能找回——这对调试和审计很重要。

6. **压缩是 pre_turn 自动驱动，不是模型手动调用**。`compact_spec` 注册的 `compact` 工具 handler 只返回 `"[use pre_turn compaction]"`（`compact.py:132`），是个占位提示。压缩时机由管线决定（每轮 turn 前），不交给模型判断——模型既感知不到压缩发生，也不需要决定何时压缩。

## 六、面试可能问到的问题

**Q1：为什么要分层，而不是每轮直接 LLM 总结一次？**
直接 LLM 总结（=只做 L4）有两个问题：一是**成本和延迟**，每轮多一次 LLM 调用，长会话里很贵；二是**信息损失**，LLM 总结是有损的，会丢掉 tool_result 的精确内容（文件全文、命令输出），模型后续若要逐字引用就拿不到。分层先用无损/低损的便宜操作把体积压下来——L1 snip 完全无损（只裁条数），L2 micro 只动老结果，L3 budget 把巨结果落盘可回查——只有这些都不够（仍超 `CONTEXT_LIMIT`）才动用 LLM 总结。本质是「能用便宜无损手段解决就不上贵的有损手段」的经济性 + 信息保真权衡。

**Q2：tool_use/tool_result 孤儿为什么会让 API 报错？**
Anthropic Messages API 要求每个 `tool_use` block 必须有按 `tool_use_id` 配对的 `tool_result`，且 `tool_result` 不能脱离 `tool_use` 单独存在。`tool_use` 在 assistant 消息、`tool_result` 在紧随其后的 user 消息——跨消息配对。盲切把这对拆散（tool_use 进中段、tool_result 留在 tail 开头，或反过来），孤儿 block 让 API 在请求校验阶段就 400 拒绝整包，agent loop 这轮根本发不出去。这是硬故障不是软降级，所以 `snip_compact` 必须在切边界做配对感知（`compact.py:53-60`）。

**Q3：`KEEP_RECENT=3` 怎么定的？**
`KEEP_RECENT=3`（`compact.py:8`）控制 L2 保留最近几个 tool_result 原文。3 是经验值：最近 1-2 个 tool_result 通常是当前子任务正在用的产物（模型马上要引用），必须留原文；再往前的是已完成步骤的产物，可以被占位符替换而模型仍能从对话语义推断「做过什么」。太小（如 1）会把模型正在用的结果替换掉、逼它重跑工具；太大（如 10）压缩力度不够。3 是「近期工作集」的保守估计。注意它和 snip 的 `head=3` 是不同的 3——head 保留对话开头 3 条消息，`KEEP_RECENT` 保留最近 3 个 tool_result，数值相同是巧合不是耦合。

**Q4：L3 落盘和 L2 占位有什么区别？为什么 L3 要在 L2 之前跑？**
- L2 micro（`compact.py:67-77`）：对「老的」tool_result（超出最近 `KEEP_RECENT` 个的），>120 字符就替换成固定占位符。**原文丢弃、不可回查**，纯内存替换，针对「数量多但单个不大」的老结果。
- L3 budget（`compact.py:80-101`）：只在**总体积超 `max_bytes=200_000`** 时触发，挑最大的几个、单个 >`PERSIST_THRESHOLD=30_000` 的结果**写到磁盘** `.task_outputs/tool-results/{tool_use_id}.txt`，原位替换成带 path 的 2000 字符预览。**原文落盘、可回查**，针对「少数巨型结果」。

本质区别：L2 是「丢」（廉价、不可逆），L3 是「挪」（稍贵、可逆）。L3 必须在 L2 之前跑——否则 L2 会先把巨结果替换成占位符，L3 就再也看不到原始内容去落盘了。这是 `make_pre_turn` 里 L3→L1→L2 顺序（`compact.py:140-142`）的关键原因：是数据可见性的正确性约束，不是成本排序。

**Q5：压缩会丢信息吗？**
分情况。L1 snip 完全无损（只删中段条数，head/tail 原文保留）。L2 micro 有损且不可逆（老结果原文丢弃）。L3 budget 有损但可回查（原文落盘）。L4 history 有损但可回查（原文写成 `.transcripts/transcript_*.jsonl` 落盘，LLM 只保留「关键决策和文件路径」）。所以严格说只有 L1 无损；L2/L3/L4 都有损，但 L3/L4 把原文落盘了，**L2 是唯一真正「丢」的**。这也是 L2 只对 >120 字符的老结果下手、且只动 `KEEP_RECENT` 之外的原因——把不可逆损失限制在「模型大概率不再需要逐字引用」的范围。

**Q6：`reactive_compact` 什么时候触发？和 pre_turn 里的 L4 有什么区别？**
`reactive_compact`（`compact.py:122-123`）直接转调 `compact_history`，是「应急通道」。pre_turn 里的 L4 是**预防性**的——每轮 turn 开始前检查 `estimate_size(messages) > CONTEXT_LIMIT` 就总结（`compact.py:143-144`），在请求发出之前把体积压下来。`reactive_compact` 是**响应性**的——当预防没兜住（比如单条新消息就超大）、运行时撞到 API 的 `prompt_too_long` 错误时，由上层 agent loop 调用它做一次硬总结救场。两者底层都是 `compact_history`（都是一次 LLM 总结 + transcript 落盘），区别只在触发时机：一个在 turn 前、一个在撞墙后。

**Q7：deep-copy 为什么重要？**
L2 和 L3 都用 `out = [json.loads(json.dumps(m, default=str)) for m in messages]`（`compact.py:72, 87`）深拷贝后再改 `out`。原因：`messages` 是 agent loop 的核心状态，会被多轮复用，也可能被 reactive_compact、回查、并发/重试路径读取。如果直接在原 `messages` 上把 tool_result content 改成占位符，会**永久污染输入**——原始内容再也拿不回来，后续任何需要原文的路径都失效；更糟的是原地改会造成难以追踪的状态耦合。深拷贝保证压缩是「产出一份新的压缩视图」而非「破坏原始证据」。代价是内存翻倍加一次序列化，但对正确性可接受。注意 `estimate_size`（`compact.py:12-16`）只读不改，所以不需要拷贝。

**Q8：Context Compact 和 Memory 的区别？**
- Context Compact 是**会话内**的体积管理，目标是让当前对话能继续跑而不撞窗口上限。它操作的就是 `messages` 列表本身，产出还是 messages（或一条 `[Compacted]` 总结），生命周期和会话绑定，会话结束即丢弃（落盘的 transcript/tool-results 除外）。它是**被动**的——为了腾地方。
- Memory 类机制是**跨会话**的持久化记忆，目标是让信息在不同会话间延续，是**有意选择**「要记住什么」，写入持久存储、按需检索注入。它是**主动**的——为了积累知识。

压缩丢的信息（尤其 L2）恰恰是「这次会话用完就不需要」的；Memory 保留的是「下次还要用」的。两者互补：压缩管短期工作记忆的容量，Memory 管长期记忆的积累。
