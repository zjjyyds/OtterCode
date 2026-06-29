# LLM 后端抽象层 —— 双后端可切换

> 一句话定位：`LLMClient` 协议统一了 Anthropic 和 OpenAI 兼容(含 GLM)两种后端，循环和工具完全不认具体 SDK。

## 一、整体架构定位

OtterCode 的 agent 循环(`ottercode/core/loop.py`)只做三件事：调 LLM、分发工具、把工具结果塞回消息历史。它不应该关心底层是 Anthropic 原生 SDK 还是 OpenAI 兼容 SDK，更不应该被某个 SDK 的数据结构绑架。为此，`ottercode/llm/` 目录提供了一层薄抽象：

- **切换模型不改业务代码**：循环里只有 `self.client.create(msgs, system, tools)`(`core/loop.py:42`)，换后端只是换 `client` 的实现，循环、工具注册表、hook 机制一行都不用动。
- **测试可 mock**：`LLMClient` 是 `typing.Protocol`，结构化类型(structural typing)，任何"长得像"的对象都能替身，单测里塞一个返回固定 `Response` 的 fake 即可，不需要继承任何基类、也不需要真去打网络。
- **隔离 SDK 差异**：Anthropic 与 OpenAI 在消息格式、工具调用格式、stop reason 命名上都不一样，这些差异全部封进各自后端类，对外只吐统一的 `Response`。

关键点：这里用的是 **Protocol(结构化类型)** 而不是 ABC。`LLMClient` 不被任何后端显式继承(`AnthropicLLM`/`OpenAILLM` 的类定义里都没有写 `LLMClient`)，只要它们的 `create` 方法签名匹配协议，就自动满足类型——这是鸭子类型的静态化，解耦了"接口定义"和"实现声明"。

## 二、核心数据结构

全部定义在 `ottercode/llm/base.py`，是普通 `@dataclass`，不依赖任何 SDK：

```python
# ottercode/llm/base.py:6-10
@dataclass
class ToolCall:
    id: str
    name: str
    input: dict          # 工具入参，已经是解析好的 dict

# ottercode/llm/base.py:13-21
@dataclass
class Block:
    """A single content block of an assistant turn.
    type is "text" or "tool_use". Exactly one of text/tool_call is set.
    """
    type: str            # "text" | "tool_use"
    text: str | None
    tool_call: ToolCall | None

# ottercode/llm/base.py:24-28
@dataclass
class Response:
    content: list[Block]      # 一轮 assistant 的所有内容块
    stop_reason: str          # "end_turn" | "tool_use" | ... 直接透传后端语义
    tool_calls: list[ToolCall] # 便捷视图：从 content 里抽出的 tool_use 块

# ottercode/llm/base.py:31-33
class LLMClient(Protocol):
    def create(self, messages: list, system: str, tools: list) -> Response:
        ...
```

几个设计要点：

- `Block` 用 `type` 字段做带标签联合(tagged union)，`text` 和 `tool_call` 互斥——这正好对齐 Anthropic 的 content block 模型，也是循环 `_assistant_content`(`core/loop.py:90-99`)重建消息时的依据。
- `Response` 同时给了 `content`(完整块序列)和 `tool_calls`(纯工具调用列表)。后者是前者的投影，循环 `core/loop.py:62,66` 直接拿 `response.tool_calls` 去分发，省得每次再过滤一遍。
- `messages: list` 故意写成裸 `list` 而非强类型——因为它承载的是循环维护的 plain-dict 消息(Anthropic 形状，见下文)，类型层不锁死，方便各后端自行解读。

## 三、核心代码讲解

### 1. `base.py` 的统一协议

见上节。协议只有一个方法 `create(messages, system, tools) -> Response`，入参是循环视角的"消息历史 + 系统提示 + 工具规格"，出参是统一的 `Response`。这是整个抽象层的契约边界——后端要做的事就是把这三样东西翻译成自家 SDK 能懂的形状，再把 SDK 的返回翻译回 `Response`。

### 2. `anthropic.py` 透传

`AnthropicLLM` 几乎是"零转换"后端，因为循环维护的 plain-dict messages **本就是 Anthropic 格式**。循环里 assistant 回合和 tool_result 回合是这样入历史的：

```python
# ottercode/core/loop.py:54
messages.append({"role": "assistant", "content": content})
# ottercode/core/loop.py:83-87 —— 工具结果作为 user 消息的 content 块
results.append({"type": "tool_result",
                "tool_use_id": tc.id,
                "content": result.content,
                "is_error": result.is_error})
messages.append({"role": "user", "content": results})
```

`content` 本身又是 `[{"type":"text","text":...}, {"type":"tool_use","id":...,"name":...,"input":...}]`(`core/loop.py:90-99`)——和 Anthropic API 的 content block 一模一样。所以 `create` 直接把 `messages`、`system`、`tools` 透传给 SDK：

```python
# ottercode/llm/anthropic.py:17-21
def create(self, messages, system, tools) -> Response:
    client = self._ensure_client()
    response = client.messages.create(
        model=self.model, system=system,
        messages=messages, tools=tools or None, max_tokens=8000)
```

唯一要做的是把 SDK 返回的 content block 转成自家的 `Block`/`ToolCall`：

```python
# ottercode/llm/anthropic.py:24-32
for b in response.content:
    if b.type == "text":
        blocks.append(Block(type="text", text=b.text, tool_call=None))
    elif b.type == "tool_use":
        tc = ToolCall(id=b.id, name=b.name, input=dict(b.input))  # dict() 见第五节
        blocks.append(Block(type="tool_use", text=None, tool_call=tc))
        tool_calls.append(tc)
return Response(content=blocks, stop_reason=response.stop_reason,
                tool_calls=tool_calls)
```

注意 `stop_reason` 直接透传 SDK 原值——Anthropic 本来就用 `"tool_use"`/`"end_turn"`，和循环 `core/loop.py:62` 的判断完全一致，无需映射。

客户端本身懒构造(`anthropic.py:10-15`)：`_client` 初始为 `None`，首次 `create` 才 `import` 并实例化 `Anthropic`，`base_url` 走 `ANTHROPIC_BASE_URL` 环境变量。

### 3. `openai_compat.py` 的双向转换

这是抽象层里"有活干"的后端。OpenAI Chat Completions 的消息/工具格式与 Anthropic 差异显著，需要在入参和出参两端都做翻译。

**入参：messages 双向转换**(`openai_compat.py:20-50`)

- **assistant 的 `tool_use` 块 → OpenAI `tool_calls`**：OpenAI 把工具调用挂在 message 的 `tool_calls` 字段，且 `arguments` 必须是 **JSON 字符串**(不是 dict)。所以要把 Anthropic 形状的 `{"type":"tool_use","input":{...}}` 改写成 `{"id":..., "type":"function", "function":{"name":..., "arguments": json.dumps(input)}}`：

  ```python
  # ottercode/llm/openai_compat.py:33-37
  for b in content:
      if isinstance(b, dict) and b.get("type") == "tool_use":
          tool_calls.append({"id": b["id"], "type": "function",
                             "function": {"name": b["name"],
                                          "arguments": json.dumps(b.get("input", {}))}})
  ```

- **user 的 `tool_result` 块 → 独立的 `role:"tool"` 消息**：Anthropic 把工具结果塞在 user 消息的 content 里；OpenAI 要求每个工具结果是一条独立的 `{"role":"tool","tool_call_id":...,"content":...}` 消息。一条 Anthropic user 消息可能展开成多条 OpenAI 消息：

  ```python
  # ottercode/llm/openai_compat.py:44-49
  for b in content:
      if isinstance(b, dict) and b.get("type") == "tool_result":
          out.append({"role": "tool", "tool_call_id": b.get("tool_use_id"),
                      "content": b.get("content", "")})
      elif isinstance(b, dict) and b.get("type") == "text":
          out.append({"role": "user", "content": b.get("text", "")})
  ```

- **system 提示**：Anthropic 的 `system` 是顶层独立参数；OpenAI 没有这个字段，要在 messages 最前面塞一条 `{"role":"system","content":system}`(`openai_compat.py:62`)。

**入参：tools 规格转换**(`openai_compat.py:52-58`)

Anthropic 用 `input_schema`(JSON Schema)描述工具入参；OpenAI 把它包一层成 `{"type":"function","function":{"name","description","parameters"}}`，`parameters` 就是原来的 `input_schema`：

```python
# ottercode/llm/openai_compat.py:55-57
return [{"type": "function",
         "function": {"name": t["name"], "description": t.get("description", ""),
                      "parameters": t.get("input_schema", {"type": "object"})}}
        for t in tools]
```

**出参：tool_calls 反序列化**(`openai_compat.py:66-86`)

OpenAI 返回的 `msg.tool_calls` 里 `arguments` 是 JSON 字符串，要 `json.loads` 回 dict 才能塞进 `ToolCall.input`。同时这段代码要兼容两种来源——OpenAI SDK 返回的是 Pydantic 对象(用属性访问 `tc.function.name`)，而轻量测试 fake 返回的是 plain dict(用 `tc["function"]`)：

```python
# ottercode/llm/openai_compat.py:74-82
func = tc["function"] if isinstance(tc, dict) else tc.function
tc_id = tc["id"] if isinstance(tc, dict) else tc.id
fname = func["name"] if isinstance(func, dict) else func.name
fargs = func["arguments"] if isinstance(func, dict) else func.arguments
try:
    inp = json.loads(fargs)
except Exception:
    inp = {}                      # 解析失败兜底空 dict，不让一轮对话崩掉
call = ToolCall(id=tc_id, name=fname, input=inp)
```

最后 `stop_reason` 这一项 OpenAI 没有 Anthropic 那套语义，得自己合成：有 tool_calls 就当 `"tool_use"`，否则 `"end_turn"`，对齐循环 `core/loop.py:62` 的判断：

```python
# ottercode/llm/openai_compat.py:85
stop = "tool_use" if tool_calls else "end_turn"
```

## 四、registry 选后端

`ottercode/llm/registry.py` 的 `make_client(config)` 是唯一的后端工厂，按 `config.llm_backend` 字段选实现：

```python
# ottercode/llm/registry.py:5-14
def make_client(config) -> "object":
    """Build an LLMClient from a Config. Imports backend lazily."""
    backend = config.llm_backend
    if backend == "anthropic":
        from ottercode.llm.anthropic import AnthropicLLM
        return AnthropicLLM(model=config.model)
    if backend == "openai":
        from ottercode.llm.openai_compat import OpenAILLM
        return OpenAILLM(model=config.model)
    raise ValueError(f"unknown llm_backend: {backend}")
```

**为什么懒导入(import 放在函数体里而不是模块顶部)**：

1. **不强依赖 SDK**：用户只用 Anthropic 后端时，就不该因为机器上没装 `openai` 包而 import 报错；反之亦然。懒导入让两个 SDK 成为各自后端的"可选依赖"。
2. **测试 monkeypatch 友好**：循环入口 `cli/app.py` 特意通过模块对象访问工厂，而不是 `from ... import make_client` 顶部绑定：

   ```python
   # ottercode/cli/app.py:12-15  注释原文
   # Resolve make_client through the module object so test monkeypatching of
   # ottercode.llm.registry.make_client takes effect (a bare
   # `from ... import make_client` would bind the name locally and bypass it).
   client = llm_registry.make_client(config)
   ```

   测试里 `monkeypatch.setattr(registry, "make_client", fake_factory)` 就能让整个 CLI 走假后端。如果工厂在别处被顶部 `import` 绑死，monkeypatch 就会被绕过——这条注释正是被踩过坑后留下的。
3. **启动更快/更省内存**：未使用的后端模块根本不会被加载。

返回类型标注成 `"object"` 而非 `LLMClient` 是有意为之——保持工厂与协议的松耦合，避免循环导入，也方便测试 fake 不必假装实现协议。

## 五、关键设计决策

1. **统一 messages 是 Anthropic 形状(薄透传)而非中立中间格式**。一个看似更"干净"的做法是定义一套中立的消息中间表示，再让两个后端各自从中立格式翻译。但 OtterCode 反其道而行：循环直接维护 Anthropic 形状的 plain-dict messages，于是 `AnthropicLLM` 零转换透传，`OpenAILLM` 只做单向翻译(Anthropic→OpenAI)。
   - **权衡**：好处是后端代码量最小、Anthropic 路径几乎无开销、循环和协议都自然贴合 Anthropic 的 content-block 模型；代价是循环对 Anthropic 形状有隐式依赖，新增第三种形状差异大的后端(比如不走 content block 的)时，转换成本会集中在那个新后端里。在"双后端、且其一就是 Anthropic"的现实约束下，这个取舍是划算的。

2. **lazy import**(见第四节)。两个 SDK 都是可选依赖，工厂与各后端类内部懒加载，启动不依赖任何 SDK。

3. **`dict(b.input)` 防 SDK 对象别名**(`anthropic.py:28`)。Anthropic SDK 返回的 `b.input` 虽然本质是 dict，但可能是 SDK 内部的映射对象或被缓存的对象。`dict(...)` 做一次浅拷贝，让 `ToolCall.input` 成为一个独立的 plain dict——这样循环或工具后续若改动了 `tc.input`，不会反向污染 SDK 缓存的响应对象，把"我们的数据"和"SDK 的数据"在引用层面隔离开。这是个便宜但有效的防御性拷贝。

4. **OpenAI `tool_call.arguments` 的 JSON 解析容错**(`openai_compat.py:78-81`)。OpenAI 把工具入参序列化成 JSON 字符串传输，必须 `json.loads` 才能得到 `ToolCall.input` 需要的 dict。但模型偶尔会产出不合法或空字符串，`try/except` 兜底成 `{}`，保证这一轮至少能把工具调用派发出去(工具自己再处理空入参)，而不是让整个 agent 循环因为一个解析异常而中断。这是"局部失败不拖垮全局"的韧性设计。

5. **出参兼容 Pydantic 对象与 plain dict**(`openai_compat.py:74-77`)。同一段解析代码同时服务真实 OpenAI SDK(Pydantic 模型，属性访问)和测试 fake(plain dict，下标访问)，靠 `isinstance(tc, dict)` 分支。这让测试 fake 不必构造 Pydantic 对象，降低单测成本。

## 六、面试可能问到的问题

**Q1：为什么用 `Protocol` 不用 `ABC`？**

`Protocol` 是结构化类型(structural / nominal typing 之分)：一个类只要拥有协议定义的方法签名就算"实现"了协议，不需要显式继承，也不需要 `@override`。这里 `AnthropicLLM` 和 `OpenAILLM` 的类定义里都没写 `(LLMClient)`，但它们都满足协议——类型检查器(基于 `from __future__ import annotations` + `Protocol`)能识别。好处有三：(1)后端类与协议解耦，改协议不必动后端继承链；(2)测试 fake 不必继承任何基类，写个普通类带个 `create` 方法就能替身，对单元测试极友好；(3)避免 ABC 带来的元类冲突和实例化约束。ABC 是 nominal typing，强调"是什么"；Protocol 是鸭子类型的静态化，强调"能做什么"——对一个纯接口边界来说后者更合适。

**Q2：Anthropic 和 OpenAI 的 tool_use 格式到底差在哪？**

三个层面。**调用方**：Anthropic 把工具调用作为 assistant 消息 content 里的一个 `{"type":"tool_use","id","name","input":{...}}` 块，`input` 是原生 dict；OpenAI 把它挂在 message 的 `tool_calls` 字段，结构是 `{"id","type":"function","function":{"name","arguments":"<JSON字符串>"}}`，`arguments` 是 JSON 字符串而非 dict。**结果方**：Anthropic 把工具结果作为 user 消息 content 里的 `{"type":"tool_result","tool_use_id","content","is_error"}` 块；OpenAI 要求每个结果是一条独立的 `{"role":"tool","tool_call_id","content"}` 消息，一条 user 消息会展开成多条。**描述方**：Anthropic 用 `input_schema`(裸 JSON Schema)；OpenAI 把它包成 `{"type":"function","function":{"name","description","parameters":<JSON Schema>}}`。`openai_compat.py` 的全部工作就是这三处的双向翻译。

**Q3：为什么把统一 messages 定成 Anthropic 形状，而不是中立中间格式？**

因为现实约束是"双后端、且其一就是 Anthropic"。若定义中立格式，则两个后端都要写"中立→自家"的翻译，且循环要先把 Anthropic 形状转中立再交后端——多一跳。而定成 Anthropic 形状后：Anthropic 后端零转换透传(`anthropic.py:19-21` 直接 `messages=messages`)，OpenAI 后端只做单向翻译，总代码量最小。代价是中立性丧失：循环对 Anthropic content-block 模型有隐式依赖。但这个依赖很轻(就是 plain dict 的字段约定)，且协议层(`Response`/`Block`)是真正中立的，循环拿到的已经是统一 `Response`。在当前后端集合下，性价比最高。

**Q4：lazy import 到底带来什么好处？**

三方面。(1)**可选依赖**：只用 Anthropic 的用户不必装 `openai` 包也能跑，反之亦然——`registry.py` 和各后端类都把 SDK import 放函数体内，未用到的后端模块根本不加载。(2)**测试 monkeypatch**：`cli/app.py:12-15` 特意通过 `llm_registry.make_client(config)` 访问工厂而非顶部 `from import`，这样测试 `monkeypatch.setattr(registry, "make_client", fake)` 才能生效；顶部绑定会把名字绑死在调用方局部作用域，绕过 monkeypatch。(3)**启动开销**：冷启动不加载任何 SDK，更快更省内存。

**Q5：如何 mock 测试这个抽象层？**

两条路。(1)**替换工厂**：`monkeypatch.setattr(ottercode.llm.registry, "make_client", lambda cfg: FakeClient())`，`FakeClient` 是个带 `create(messages, system, tools) -> Response` 方法的普通类，返回预制 `Response`(几个 `Block` + `tool_calls`)，就能驱动整个 agent 循环跑工具分发逻辑，完全不碰网络。(2)**直接构造循环**：单测 `AgentLoop` 时直接 `AgentLoop(client=FakeClient(), ...)`，连工厂都不经过。因为 `LLMClient` 是 Protocol，fake 不用继承任何东西。`openai_compat.py:74-77` 那段 `isinstance(tc, dict)` 分支就是为了让 fake 用 plain dict 而非 Pydantic 对象表示 tool_calls，进一步降低 mock 成本。

**Q6：GLM 怎么接进来的？**

GLM(智谱)提供 OpenAI 兼容的 Chat Completions 端点，所以它复用 `OpenAILLM` 而不是新写一个后端。配置上把 `llm_backend` 设成 `"openai"`、`model` 设成 GLM 型号，再通过环境变量 `OPENAI_BASE_URL` 指向 GLM 的兼容端点、`OPENAI_API_KEY` 填 GLM 的 key——`openai_compat.py:11-18` 的 `_ensure_client` 正是读这两个环境变量构造 `OpenAI` 客户端。所以"接 GLM"在代码层是零改动的，纯属配置。这也是抽象层选 OpenAI 兼容协议作为第二个后端的回报：一个实现覆盖了所有 OpenAI 兼容厂商(GLM、DeepSeek、Moonshot 等)。

**Q7：OpenAI 的 `tool_call.arguments` 为什么一定要 JSON parse？能不能直接用？**

不能。OpenAI Chat Completions 协议把工具入参序列化成 **JSON 字符串**在网络上传(因为工具入参是任意结构化数据，HTTP/JSON 接口只能传字符串)，所以 SDK 拿到的 `function.arguments` 是 `str` 类型，比如 `'{"path":"/tmp","mode":"r"}'`。而我们的 `ToolCall.input` 字段(`base.py:10`)是 `dict`——循环 `core/loop.py:77` 直接 `registry.dispatch(tc.name, tc.input)` 把它当 dict 传给工具函数。所以必须 `json.loads` 把字符串解回 dict。Anthropic 那边没这步，因为它的 `tool_use.input` 原生就是 dict。这个不对称是两套 API 设计差异的直接体现。`try/except → {}`(`openai_compat.py:78-81`)是兜底：模型偶尔吐空串或非法 JSON，解析失败给空 dict 让工具调用仍能派发，避免单次解析错误击穿整个 agent 循环。

**Q8：切换后端，业务代码(循环、工具、hook)要改吗？**

不用。循环只通过 `LLMClient.create` 协议与后端交互(`core/loop.py:42`)，拿到的是统一 `Response`；工具注册表产出的是 `input_schema` 形态的 specs，由后端各自转换；hook 看到的也是统一 `Response` 和 plain-dict messages。切换后端只改配置(`llm_backend` 字段 + 对应环境变量)，`make_client` 会选出对应实现。唯一的前提是：循环维护的消息是 Anthropic 形状(这是"薄透传"决策的代价)，而 `OpenAILLM._convert_messages` 已经把这个形状单向翻译成 OpenAI 形状，所以业务侧无感。若将来接入一个形状完全不同的后端，转换逻辑会集中在新后端类内部，仍然不污染循环——这正是抽象层的价值边界。
