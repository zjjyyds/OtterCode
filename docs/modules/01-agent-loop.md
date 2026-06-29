# 01 · Agent Loop —— 不可变的核心循环

> 一句话定位：OtterCode 的中枢，一个 while 循环驱动整个 agent。所有机制都挂在它周围，循环本体三阶段不改。

## 一、整体架构定位

`AgentLoop` 是 OtterCode 整个 agent 系统的中枢。它做的事情本质上很朴素：调用 LLM → 把助手回复写回消息历史 → 若 LLM 要求调用工具就分发工具、把结果作为新的 user 消息喂回去 → 重复，直到 LLM 不再要求工具为止。整个系统的“思考—行动—观察”节拍都由这一个循环驱动，任何上层机制（子 agent、记忆压缩、权限校验、遥测、重试……）都不直接改写这段控制流，而是挂到循环暴露的固定挂载点上。

“不可变”是它的核心设计原则，指的是**循环本体的三阶段控制流对所有人都是只读契约**：pre_turn → LLM 调用 + append assistant → post_turn → stop 判断 → pre_tool_use → dispatch → post_tool_use → append results。无论加多少机制，这段骨架的字节级顺序都不变。这样做换来三件事：第一，循环自身只有一条路径要测，回归测试面极小；第二，机制之间彼此正交，不会因为某条 if/else 互相挤进同一段代码而耦合；第三，新机制接入零回归——只要走挂载点，最坏情况是钩子不生效，绝不会让原有循环跑不动。

它和周边模块的关系也很清晰：循环只依赖 `LLMClient`（`ottercode/llm/base.py`，一个 `create(messages, system, tools) -> Response` 的 Protocol）和 `Registry`（`ottercode/core/tools.py`，提供 `specs()` 给 LLM 看、`dispatch()` 真正执行）。LLM 怎么实现、工具怎么写，循环一概不关心，只认 `Response` 这个数据结构。这种“中枢只认接口、机制挂在钩子上”的分层，是 OtterCode 能持续叠加能力而不腐烂的根基。

## 二、核心数据结构

循环周边有五个关键类型，分布在两个文件里：

**`AgentLoop`**（`ottercode/core/loop.py:7`）—— 循环本体。构造参数除了 `client`、`registry`、`system`，还有 5 个默认 `None` 的钩子（`pre_turn` / `post_turn` / `pre_tool_use` / `post_tool_use` / `llm_call_wrapper`）和一个 `max_turns=50` 的安全阀。所有机制都通过这 6 个入口接入。

**`Response`**（`ottercode/llm/base.py:24-28`）—— LLM 一次调用的返回值：

```python
# ottercode/llm/base.py:24-28
@dataclass
class Response:
    content: list[Block]       # 本轮内容块（文本 + tool_use 混排）
    stop_reason: str           # 停止原因，"tool_use" 表示还要继续调工具
    tool_calls: list[ToolCall] # 从 content 里抽出的工具调用，便于循环直接遍历
```

**`Block`**（`ottercode/llm/base.py:13-21`）—— 助手一回合里的单个内容块。`type` 是 `"text"` 或 `"tool_use"`，二者恰好一个有值：文本块带 `text`，工具块带 `tool_call`。

**`ToolCall`**（`ottercode/llm/base.py:6-10`）—— 一次工具调用：`id`（配对 tool_result 用）、`name`、`input`（dict）。它既出现在 `Block.tool_call` 里，也被汇总进 `Response.tool_calls` 方便循环遍历。

**`ToolResult`**（`ottercode/core/tools.py:7-10`）—— 工具执行结果：`content: str` + `is_error: bool = False`。循环把它的字段展开成 `tool_result` 消息块（`ottercode/core/loop.py:83-86`）。

配套的 `Registry`（`ottercode/core/tools.py:21-43`）持有 `ToolSpec`，`specs()` 产出给 LLM 的工具清单，`dispatch(name, input)` 内部自带 try/except，未知工具或 handler 抛异常都返回 `is_error=True` 的 `ToolResult`，不会把异常漏进循环。

## 三、核心代码讲解

`run()` 是循环本体（`ottercode/core/loop.py:33-88`），整段控制流如下：

```python
# ottercode/core/loop.py:33-88
def run(self, messages: list) -> list:
    for _ in range(self.max_turns):                         # 安全阀，默认 50
        if self.pre_turn:                                   # 挂载点① pre_turn
            try:
                self.pre_turn(messages)
            except Exception as e:
                print(f"[warn] pre_turn hook failed: {e}", file=sys.stderr)

        def call_fn(msgs):
            return self.client.create(msgs, self.system, self.registry.specs())

        if self.llm_call_wrapper:                           # 挂载点② llm_call_wrapper（包 LLM 调用）
            try:
                response = self.llm_call_wrapper(call_fn, messages)
            except Exception as e:
                print(f"[warn] llm_call_wrapper hook failed: {e}", file=sys.stderr)
                response = call_fn(messages)                # wrapper 挂了也兜底直接调
        else:
            response = call_fn(messages)

        content = self._assistant_content(response)         # Block[] → 消息块
        messages.append({"role": "assistant", "content": content})

        if self.post_turn:                                  # 挂载点③ post_turn
            try:
                self.post_turn(response, messages)
            except Exception as e:
                print(f"[warn] post_turn hook failed: {e}", file=sys.stderr)

        if response.stop_reason != "tool_use" or not response.tool_calls:
            return messages                                  # 不再调工具，本轮结束

        results = []
        for tc in response.tool_calls:
            denied = None
            if self.pre_tool_use:                           # 挂载点④ pre_tool_use（可否决）
                try:
                    denied = self.pre_tool_use(tc)
                except Exception as e:
                    print(f"[warn] pre_tool_use hook failed: {e}", file=sys.stderr)
                    denied = None
            if denied is not None:
                result = ToolResult(denied, is_error=True)  # 被否决：直接当错误结果
            else:
                result = self.registry.dispatch(tc.name, tc.input)  # 挂载点⑤⑥ 工具执行
            if self.post_tool_use:                          # 挂载点⑤ post_tool_use
                try:
                    self.post_tool_use(tc, result)
                except Exception as e:
                    print(f"[warn] post_tool_use hook failed: {e}", file=sys.stderr)
            results.append({"type": "tool_result",
                            "tool_use_id": tc.id,
                            "content": result.content,
                            "is_error": result.is_error})
        messages.append({"role": "user", "content": results})  # tool_result 走 user 角色
    return messages
```

逐段拆解六个挂载点的位置：

- **挂载点① pre_turn**（`loop.py:35-39`）：每轮 LLM 调用前触发，拿到整个 `messages`。典型用途是注入上下文、做记忆压缩、限流。它能改 `messages`。
- **LLM 调用**（`loop.py:41-51`）：`call_fn` 把 `registry.specs()` 作为工具清单传给 `client.create`。这里被**挂载点② `llm_call_wrapper`** 包了一层，wrapper 拿到 `(call_fn, messages)`，可以在外面包缓存、流式、重试、遥测；wrapper 自己抛异常时循环会兜底直接调 `call_fn`，保证 LLM 一定被调到。
- **append assistant**（`loop.py:53-54`）：`_assistant_content` 把 `Response.content` 里的 `Block` 翻译成消息块——文本块照搬，`tool_use` 块展开成 `{id, name, input}`（`loop.py:90-99`）。然后以 `role=assistant` 入历史。
- **挂载点③ post_turn**（`loop.py:56-60`）：助手回合入历史之后触发，拿到 `(response, messages)`。用途是观测/审计、触发子 agent、日志。此时 assistant 消息已落盘，但还没决定是否继续。
- **stop 判断**（`loop.py:62`）：`stop_reason != "tool_use" or not response.tool_calls` 就 `return`。这是循环唯一的退出点（除 max_turns 耗尽外）。只有当 LLM 明确要调工具**且**确实给出了工具调用时，才进入工具分发。
- **工具分发**（`loop.py:65-87`）：对每个 `ToolCall`，先过**挂载点④ `pre_tool_use`**——它能返回非 `None` 值来**否决**这次调用，否决结果直接当 `is_error=True` 的 `ToolResult`（`loop.py:74-75`），实现权限/校验。否则由 `registry.dispatch` 真正执行（**挂载点⑥ 工具注册**，机制通过注册 `ToolSpec` 接入）。执行后过**挂载点⑤ `post_tool_use`** 做审计/日志。最后所有结果打包成一条 `role=user` 的消息（`tool_use_id` 与 `tc.id` 配对），喂回下一轮。

## 四、如何挂载机制（不写进循环）

循环只提供挂载点，机制通过两种方式接入，**绝不去改 `run()` 的控制流**：

1. **注册工具**：往 `Registry` 里塞 `ToolSpec`。这是给 agent 加“能力”——LLM 根据工具描述自己决定调不调。循环只通过 `registry.specs()` 把清单透给 LLM、用 `registry.dispatch()` 执行，工具的语义完全在循环之外。
2. **挂钩子**：在五个钩子点之一注入 `Callable`。钩子是横切关注点，能看到每一轮/每一次工具调用，`pre_tool_use` 还能一票否决。钩子和工具不同：工具由 LLM 主动选择调用，钩子由循环在固定时机无条件触发。

这样设计是为了**开闭原则**：对扩展开放（加机制走钩子/工具），对修改关闭（`run()` 不动）。代价是钩子签名要提前约定好，但换来的是循环只有一条路径，机制可以独立单测——给 `AgentLoop` 喂一个 mock `client` 和空 `Registry`，再传被测钩子，就能断言钩子在正确时机被调用、且循环行为不变。可测试性正是“不可变”带来的最大红利。

## 五、关键设计决策

- **默认 `None` 零回归**：5 个钩子默认 `None`（`loop.py:17-21`），每个调用点都先 `if self.xxx:`（`loop.py:35/44/56/68/78`）。不传任何钩子时，循环退化成纯“调 LLM + 分发工具”的朴素循环，行为与无机制时完全一致。新机制接入最坏只是钩子不生效，不可能让原有流程跑崩。
- **`max_turns` 防失控**：`for _ in range(self.max_turns)`（`loop.py:34`，默认 50）。没有它，一个总是回复“请再调一次”的工具或一个陷入死循环的 LLM 会无限烧 token。耗尽后直接 `return messages`（`loop.py:88`），调用方能看到部分进度而不是 hang 死。
- **钩子异常保护**：`pre_turn`/`post_turn`/`pre_tool_use`/`post_tool_use`/`llm_call_wrapper` 全部裹 `try/except`，异常只 `print` 到 `stderr` 不外抛（`loop.py:36-39/45-49/57-60/69-73/79-82`）。尤其 `llm_call_wrapper` 挂了还会兜底直接调 `call_fn`。这意味着一个有 bug 的钩子最多让自己失效，绝不会拖垮核心循环——机制和循环之间是“故障隔离”的。
- **`stop_reason` 双保险空判**：`stop_reason != "tool_use" or not response.tool_calls`（`loop.py:62`）。`stop_reason` 由 LLM 客户端设置，自定义/适配层实现可能不可靠：若它谎报 `"tool_use"` 却没给 `tool_calls`，循环会进入分发阶段却无活可干、空转甚至报错。加上 `not response.tool_calls` 这道闸，只有“明确要调工具**且**真有调用”才继续，挡住假阳性，保证继续分支总有东西可分发。

## 六、面试可能问到的问题

**Q1：为什么强调循环“不可变”？不可变带来什么好处？**
参考答案：不可变指 `run()` 的三阶段控制流（pre_turn→LLM+append→post_turn→stop 判断→pre_tool_use→dispatch→post_tool_use→append results）对所有人都是只读契约，加机制只能走 6 个挂载点，不改这段骨架。好处有三：循环只有一条路径、回归测试面极小；机制彼此正交不互相耦合；接入零回归——钩子默认 `None`、调用点都先判 `if self.xxx`，不传钩子时循环退化为朴素 LLM+工具循环，最坏情况是某机制不生效而非跑崩。

**Q2：`tool_use` 和 `tool_result` 是什么关系？为什么 `tool_result` 放在 `role=user` 的消息里？**
参考答案：`tool_use` 是助手回合里的内容块（`Block.type=="tool_use"`，带 `id/name/input`），由 `_assistant_content` 翻成 assistant 消息（`loop.py:53-54/96-98`）；`tool_result` 是工具执行结果，循环把它打包成**下一条** `role=user` 的消息喂回去（`loop.py:83-87`），用 `tool_use_id` 与 `tc.id` 配对。这遵循对话协议约定：工具调用是助手发起的“动作”，结果是环境反馈的“观察”，观察只能由 user 侧送入。循环靠 `stop_reason` 判断是否还有 `tool_use` 需要配对，配对关系是循环能多轮推进的纽带。

**Q3：`stop_reason != "tool_use"` 已经能判断该不该停了，为什么还要 `or not response.tool_calls`？**
参考答案：双保险。`stop_reason` 由 LLM 客户端设置，自定义实现或适配层可能不可靠——万一谎报 `"tool_use"` 却没附带 `tool_calls`，循环会进入分发分支却无活可干，空转甚至对空列表遍历。加上 `not response.tool_calls` 后，只有“明确要调工具**且**真有调用”才继续，挡住假阳性；同时保证只要进了工具分发分支，`response.tool_calls` 必非空，后面 `for tc in response.tool_calls` 总有东西可遍历，不会出现“声称要调工具却啥也没调”的退化轮次。这是对不可信客户端输入的防御式编程。

**Q4：钩子和工具注册都能给 agent 加能力，二者到底有什么区别？**
参考答案：维度不同。工具是 agent 的**能力**，由 LLM 根据 `registry.specs()` 的描述**自主决定**何时调用，语义在循环之外；钩子是**横切关注点**，由循环在固定时机**无条件触发**，能看到每一轮/每次调用。最关键的差别是 `pre_tool_use` 钩子能**一票否决**——返回非 `None` 即把这次调用拦成 `is_error=True` 的结果（`loop.py:74-75`），但它不替代工具执行，执行仍归 `registry.dispatch`。一句话：工具管“agent 能做什么”，钩子管“每次做的时候循环要附带做什么/能不能做”。

**Q5：`max_turns` 默认 50 是干什么用的？耗尽后会发生什么？**
参考答案：是安全阀，防止失控循环烧 token（`loop.py:34`）。一个总回复“请再调一次”的工具、或陷入死循环的 LLM，没有它就会无限循环。耗尽后循环退出 `for`，执行最后的 `return messages`（`loop.py:88`），把当前已累积的消息历史原样返回——调用方能拿到部分进度而非 hang 死或抛异常。它是“尽力而为 + 安全兜底”，不是错误状态。

**Q6：如何保证新接机制“零回归”？具体到代码层面是怎么做的？**
参考答案：两层保障。第一层，5 个钩子默认 `None`（`loop.py:17-21`），每个调用点都 `if self.xxx:` 先判空（`loop.py:35/44/56/68/78`），不传钩子时循环退化成朴素 LLM+工具循环，行为与无机制时字节级一致。第二层，所有钩子调用都裹 `try/except`，异常只 `print` 到 `stderr` 不外抛（`loop.py:36-39/45-49/57-60/69-73/79-82`），`llm_call_wrapper` 挂了还会兜底直接调 `call_fn`。所以一个有 bug 的钩子最多让自己这一项失效，绝不会把异常漏进核心控制流——机制和循环是故障隔离的，加机制不可能让原有流程跑崩。

**Q7：循环里到底有哪些点可以扩展？分别适合做什么机制？**
参考答案：6 个挂载点。①`pre_turn`（LLM 调用前，能改 messages）：注入上下文、记忆压缩、限流；②`llm_call_wrapper`（包整个 LLM 调用）：缓存、流式、重试、遥测/计 token；③`post_turn`（assistant 入历史后）：审计日志、触发子 agent；④`pre_tool_use`（每次工具调用前，可否决）：权限校验、参数审计、危险操作拦截；⑤`post_tool_use`（工具执行后）：结果审计、日志、指标；⑥工具注册（往 Registry 加 `ToolSpec`）：给 agent 加新能力。子 agent、记忆、权限这些 Phase 3 机制都靠这几入口接入，不动 `run()`。

**Q8：这个循环和经典 ReAct 是什么关系？**
参考答案：是 ReAct 思路的结构化实现。ReAct = Reason+Act 交替，思考（文本）和行动（工具调用）交错进行、观察结果再继续。本循环每轮 assistant 消息里文本块（reason）和 `tool_use` 块（act）混排，工具结果作为观察以 `role=user` 喂回，直到 `stop_reason != "tool_use"`（无行动需要）才结束——正是 ReAct 的“不再需要行动即终止”。区别在于：经典 ReAct 解析自由文本里的 `Action: ...`，这里 `tool_use` 是结构化 `Block`（`Block.type=="tool_use"` + `tool_call`），依赖 LLM 原生工具调用，更稳更不易解析出错。三阶段结构正好对应 ReAct 的 think-act-observe。
