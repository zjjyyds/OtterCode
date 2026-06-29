# 04 · Hooks —— 扩展点总线

> 一句话定位：挂在循环上，不写进循环里。PreToolUse/PostToolUse 等事件的扩展插口。

## 一、整体架构定位

`HookBus` 解决的是一个很朴素却反复出现的问题：**想给循环加日志、审批、监控、权限校验，但又不想改循环本体**。

`AgentLoop`（`ottercode/core/loop.py:7`）把自己定位成"不可变的核心循环"——它的三阶段控制流（调 LLM → 写回助手回复 → 分发工具）对所有机制都是只读契约。这意味着任何横切需求都不能以 `if enable_xxx:` 的形式插进 `run()` 里，否则循环就会随着机制增加不断膨胀、彼此耦合、回归测试面爆炸。`HookBus` 正是这条原则的兑现物：它是一个**事件总线**，机制把回调注册到某个事件名上，循环在固定的点 `trigger` 事件，谁注册了谁就被调用。循环只认"有没有 hook、hook 返回了什么"，完全不关心 hook 是权限校验还是埋点日志。

最典型的例子就是权限校验。`PermissionChecker`（`ottercode/permissions.py:28`）并不是循环里的一段独立 `if`，而是作为一个 **PreToolUse hook** 注册进 `HookBus` 的（`ottercode/cli/app.py:74`）：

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

循环拿到的是 `hook_bus.as_pre_tool_use()` 返回的闭包（`ottercode/hooks.py:26-29`），它内部再 `trigger("PreToolUse", tool_call)`。于是"权限"和"日志"在循环眼里是同一类东西——都是 PreToolUse 上的回调，区别只在于谁先注册、谁返回了非 None。这就是**开闭原则**的落地：对扩展开放（注册新 hook），对修改关闭（循环 `run()` 一行不改）。`enable_hooks` 和 `enable_permissions` 共用同一个 `HookBus` 实例（`app.py:69` 的 `or`），所以哪怕只开权限也会顺带把总线建出来，给将来挂更多 hook 留好位置。

## 二、核心数据结构

Hooks 模块非常薄，整个 `ottercode/hooks.py` 只有 34 行，但每个结构都值得说清。

**`EVENTS`**（`ottercode/hooks.py:3`）—— 一个元组，声明了总线认识的所有事件名：

```python
# ottercode/hooks.py:3
EVENTS = ("PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop")
```

四个事件里，`PreToolUse` 和 `PostToolUse` 已经被循环真正触发（`ottercode/core/loop.py:70`、`ottercode/core/loop.py:80`）；`UserPromptSubmit` 和 `Stop` 目前是**预留事件**——总线认得它们、可以往上面注册回调，但当前 `AgentLoop` 还没有对应的 `trigger` 点。这是一种"事件词表先于挂载点"的设计：先把可能的扩展点命名出来，等将来循环要支持"用户提交 prompt 时"或"agent 停止时"的钩子，不用再改 `EVENTS`。

**`HookBus`**（`ottercode/hooks.py:6`）—— 事件总线本体。内部状态只有一个按事件名分组的字典：

```python
# ottercode/hooks.py:13-14
def __init__(self):
    self._hooks: dict[str, list] = {e: [] for e in EVENTS}
```

构造时为 `EVENTS` 里每个事件预建一个空列表，所以已知事件的 `_hooks[event]` 一定存在。`register` 用 `setdefault` 兜底未知事件（见下文），两者结合既保证常用事件无需判空，又对未知事件名宽容。

**`register(event, callback)`**（`ottercode/hooks.py:16-17`）—— 注册回调。把 `callback` 追加到对应事件的列表尾部：

```python
# ottercode/hooks.py:16-17
def register(self, event: str, callback) -> None:
    self._hooks.setdefault(event, []).append(callback)
```

`setdefault(event, [])` 的作用是：若 `event` 不在 `EVENTS` 里（比如拼错了），不会抛 `KeyError`，而是临时建一个空列表再 append——总线对未知事件名不崩溃，只是这个回调永远不会被 `trigger` 命中（因为 `trigger` 也用 `.get(event, [])`，见下文）。

**`trigger(event, *args)`**（`ottercode/hooks.py:19-24`）—— 触发事件。按注册顺序逐个调用回调，**返回首个非 None 的结果**，否则返回 `None`：

```python
# ottercode/hooks.py:19-24
def trigger(self, event: str, *args):
    for cb in self._hooks.get(event, []):
        result = cb(*args)
        if result is not None:
            return result
    return None
```

这是整个模块最关键的一段：`if result is not None: return result` 实现**短路语义**——一旦某个回调返回非 None，后面的回调统统不再调用。对 PreToolUse 而言，"返回非 None"就是"我要否决这次工具调用"，返回的字符串就是拒绝原因。`*args` 让 `trigger` 对回调签名保持中立：PreToolUse 传一个 `tool_call`，PostToolUse 传 `tool_call, result`，总线不做任何类型检查。

**`as_pre_tool_use()` / `as_post_tool_use()`**（`ottercode/hooks.py:26-34`）—— 适配器，返回匹配循环钩子签名的闭包：

```python
# ottercode/hooks.py:26-34
def as_pre_tool_use(self):
    def pre_tool_use(tool_call):
        return self.trigger("PreToolUse", tool_call)
    return pre_tool_use

def as_post_tool_use(self):
    def post_tool_use(tool_call, result):
        return self.trigger("PostToolUse", tool_call, result)
    return post_tool_use
```

循环的 `pre_tool_use` 钩子签名是 `(tool_call) -> str|None`，`post_tool_use` 是 `(tool_call, result) -> Any`。这两个方法把"触发某个事件名"包装成循环期望的可调用对象，于是循环只管 `self.pre_tool_use(tc)`，根本不知道背后是一个事件总线。这一层闭包是"总线"和"循环挂载点"之间的解耦缝。

## 三、核心代码讲解

### register：setdefault 追加回调

`register`（`ottercode/hooks.py:16-17`）只有一行，但选 `setdefault` 而非 `self._hooks[event].append(...)` 是有意的。`__init__` 已经为 `EVENTS` 里每个事件预建了空列表，所以对已知事件两者等价；区别在**未知事件**：直接 `self._hooks[event]` 会抛 `KeyError`，而 `setdefault(event, [])` 会静默建一个新列表再 append。结合 `trigger` 里的 `.get(event, [])`，整条链路对"事件名拼错"是降级处理而非崩溃——回调注册了但永远不触发，问题会在"为什么我的 hook 没生效"时暴露，而不是在启动时炸掉。

### trigger：按注册顺序调用，首个非 None 即短路

`trigger`（`ottercode/hooks.py:19-24`）的逻辑分三步：

1. `self._hooks.get(event, [])` 拿到该事件的回调列表，事件不存在则拿到空列表（不崩）。
2. `for cb in ...` 按注册顺序（`append` 进来的先后）逐个调用，参数原样透传 `*args`。
3. `if result is not None: return result`——首个非 None 立即返回，**后续回调被跳过**；全部返回 None 则总返回 None。

短路语义对 PreToolUse 是"首个拒绝即生效"，对 PostToolUse 则几乎没有副作用（PostToolUse 的返回值循环并不使用，见下文）。值得强调的是：短路不仅决定"返回什么"，还决定"谁有机会运行"。一个注册在权限 hook 之后的日志 hook，当权限否决时**根本不会被调用**——这是注册顺序之所以重要的根本原因（详见第五节）。

### as_pre_tool_use / as_post_tool_use：签名适配闭包

这两个方法（`ottercode/hooks.py:26-34`）做的事是把 `trigger(事件名, ...)` 包成循环期望签名的可调用对象。`as_pre_tool_use` 返回的 `pre_tool_use(tool_call)` 只有一行：`return self.trigger("PreToolUse", tool_call)`。`as_post_tool_use` 返回的 `post_tool_use(tool_call, result)` 同理多传一个 `result`。

为什么要这一层？因为循环的挂载点是**单一可调用对象**（`self.pre_tool_use`），而总线的接口是**事件名 + 回调列表**。闭包把"事件名"固化进函数体，让循环不必知道"我调用的这个函数其实会 trigger 一个叫 PreToolUse 的事件"。这是把"多回调总线"塞进"单钩子签名"的标准手法。`PermissionChecker.as_pre_tool_use()`（`ottercode/permissions.py:45-48`）用的是同一种手法——它把自己包成 `(tool_call) -> str|None` 的闭包再注册进总线，于是权限检查器和总线的闭包是同一种形状，可以并列挂在 PreToolUse 上。

## 四、与循环挂载点的对接

总线本身不调用任何东西，真正的对接发生在 `AgentLoop.run()` 的工具分发段（`ottercode/core/loop.py:65-87`）。装配侧在 `app.py` 把 `hook_bus.as_pre_tool_use()` / `as_post_tool_use()` 作为 `pre_tool_use` / `post_tool_use` 传给 `AgentLoop`（`ottercode/cli/app.py:75-76`、`ottercode/cli/app.py:123-126`），循环内部完全不知道背后是总线。

### PreToolUse：首个非 None = 拒绝原因 → 跳过 dispatch

```python
# ottercode/core/loop.py:66-77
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

流程是：先把 `denied` 置 `None`；若有 `pre_tool_use` 钩子就调用它，**返回值赋给 `denied`**；只要 `denied is not None`，就**跳过真正的 `registry.dispatch`**，直接造一个 `ToolResult(denied, is_error=True)`——把拒绝原因当成错误结果喂回给 LLM。于是 LLM 会看到"这个工具调用失败了，原因是 …"，下一轮可以换策略。这正是 `trigger` 短路语义的最终落点：总线里首个返回非 None 的 PreToolUse hook 决定了 `denied` 的值，而这个非 None 值既拦下了工具执行、又把理由透传给了模型。

注意循环对 hook 异常的兜底（`ottercode/core/loop.py:69-73`）：钩子抛异常时打印 warn 并把 `denied` 复位为 `None`，于是**工具照常执行**——这是"hook 故障不能把整个 agent 卡死"的取舍，权限 hook 挂了不等于放行（因为复位成 None 意味着不否决），而是降级到"没有 hook"的状态。

### PostToolUse：观察结果，返回值不被使用

```python
# ottercode/core/loop.py:78-82
if self.post_tool_use:
    try:
        self.post_tool_use(tc, result)
    except Exception as e:
        print(f"[warn] post_tool_use hook failed: {e}", file=sys.stderr)
```

PostToolUse 在 `dispatch` 之后、`results.append` 之前触发，签名是 `(tool_call, result)`——既知道调了什么工具，也知道执行结果（含 `is_error`）。它天然适合做**事后观察**：日志、遥测、审计、错误率统计。循环**不接收它的返回值**（注意 `loop.py:80` 这一行没有 `denied =` 之类的赋值），所以 PostToolUse 的短路语义"返回首个非 None"在这里没有实际效果——即便某个 PostToolUse hook 返回了东西，循环也不会拿它做任何事。换句话说，PostToolUse 是纯通知型钩子，多个 hook 都会"被调用到"（直到有一个返回非 None 触发总线短路，但这对循环无影响）。

### 多个 hook 的执行模型

由于 `trigger` 是顺序遍历 + 首个非 None 短路，多个 PreToolUse hook 是**串行**执行的，优先级由 `register` 的调用顺序决定。在 `app.py:72-75` 里，`PermissionChecker` 先注册（line 74），随后 `as_pre_tool_use()` 才被创建并交给循环——所以当前实际只有一个 PreToolUse hook。但模型已经确定：**若再注册第二个 PreToolUse hook（比如日志），它会被 append 到权限 hook 之后**；一旦权限 hook 返回了拒绝字符串，第二个 hook 在这次 `trigger` 里就不会被调用。这是"否决优先于观察"的串行模型，而非"所有 hook 都跑一遍再汇总"的扇出模型。

## 五、关键设计决策

**1. 首个非 None 短路语义。** `trigger` 不是"调完所有回调再聚合"，而是"谁先返回非 None 谁就拍板"。对 PreToolUse，这天然表达"否决"——任何一个 hook 不同意，工具就不执行，理由就是这个 hook 的返回值。这种语义把"多个 hook 投票"简化成了"首个反对者胜出"，避免了"两个 hook 一个同意一个反对怎么办"的仲裁难题。代价是：观察型 hook 如果排在否决型 hook 之后，就观察不到被否决的调用（见第六节 Q&A）。

**2. 注册顺序决定优先级。** 总线不区分 hook 的"类型"或"权重"，优先级完全由 `register` 的先后决定——先注册的先跑、先有机会短路。当前代码里权限 hook 是第一个（也是唯一一个）注册的（`app.py:74`），所以它拥有最高优先级。约定上，**否决型 hook（权限、审批）应排在观察型 hook（日志、监控）之前**，这样否决能第一时间生效。但这带来一个反向问题：想让日志 hook 观察到"每一次调用（含被否决的）"，就得把它注册在权限之前——这与"否决优先"的约定恰好相反，需要使用者按需权衡。

**3. 事件类型用元组枚举。** `EVENTS`（`hooks.py:3`）是个普通元组而非枚举类，故意保持轻量。它既约束了"总线认识哪些事件"（`__init__` 据此预建列表），又留了 `UserPromptSubmit` / `Stop` 两个**尚未接线**的扩展位——事件词表先于挂载点扩张，将来给循环加新 trigger 点时不必动 `EVENTS`。用元组而非 `Enum` 是为了 `register`/`trigger` 仍接受字符串字面量，调用方写 `"PreToolUse"` 即可，零额外导入。

**4. 回调签名不统一，但由事件约定。** 总线对回调签名不做任何检查，`trigger(event, *args)` 原样透传。真正约束签名的是**事件本身**：PreToolUse 的回调约定为 `(tool_call) -> str|None`，PostToolUse 约定为 `(tool_call, result) -> Any`。这种"总线不校验、事件隐式约定"的做法换来的是极简实现（34 行），代价是签名错误只能在运行时暴露。`as_pre_tool_use` / `as_post_tool_use` 这两个适配器就是来固化约定的——它们返回的闭包签名与循环挂载点严格对齐。

**5. 未知事件返回 None 不崩。** `register` 用 `setdefault`、`trigger` 用 `.get(event, [])`，两者都对未知事件名降级处理：注册了但不会被触发，触发不存在的事件等同于无事发生并返回 `None`。这让总线永远不会因为"事件名拼错"而抛异常，符合"hook 故障不连累循环"的整体取向（与 `loop.py` 各处 try/except 一脉相承）。

**6. 权限作为 PreToolUse hook 而非独立机制。** 这是最能体现总线价值的一处决策。权限校验本可以做成循环里的第四种挂载点（`pre_tool_use` 之外的 `permission_check`），但那样循环就要多认一种概念、多一条分支。把它降格成"PreToolUse 上的一个回调"（`app.py:74`），循环只认 `pre_tool_use` 这一个钩子，权限和日志在它眼里完全平等。**复用总线**意味着加权限零改动循环、零新增挂载点，新增任何"可否决"型机制（审批、配额、敏感操作二次确认）都走同一条路。

## 六、面试可能问到的问题

**Q1：为什么需要 hooks，不直接在循环里加 if 分支？**

直接改循环会破坏 `AgentLoop` 的"不可变"契约。循环是整个系统的中枢，所有机制都依赖它的控制流稳定；一旦在里面堆 `if enable_logging: ...` `if enable_permission: ...`，三阶段骨架就被打散，机制之间会通过共享的 `if/else` 互相耦合，回归测试面随分支数指数增长。`HookBus` 把横切需求抽到循环之外——循环只在固定点 `trigger`，机制自己 `register` 回调。于是循环本体保持单一控制流、零 `if` 分支，新机制接入最坏只是"hook 不生效"，绝不会让原有循环跑不动。这是开闭原则在 agent 架构里的直接落地。

**Q2：`trigger` 的短路语义（首个非 None 即返回）解决了什么问题？又带来什么代价？**

它把"多个 hook 协商"简化成了"首个反对者拍板"。对 PreToolUse 这种需要"否决"语义的事件，短路意味着任何一个 hook 返回非 None 就立即拦截工具调用、理由即返回值，不必让其余 hook 继续跑、也不必做"多 hook 投票仲裁"。这回避了"一个 hook 同意、一个 hook 反对该听谁的"这类无解问题。代价是**观察型 hook 的覆盖范围取决于它的注册位置**：排在否决型 hook 之后的观察 hook，遇到否决时根本不会被调用，因此观察不到被否决的调用。要观察全量调用（含被否决的），必须把观察 hook 注册在所有否决 hook 之前。这是"短路"相对"全跑一遍再聚合"的核心权衡。

**Q3：多个 PreToolUse hook 的执行顺序由什么决定？权限 hook 排在哪？**

完全由 `register` 的调用顺序决定——`append` 进列表的先后即执行先后，没有优先级权重字段。在 `app.py:72-75` 中，`PermissionChecker` 是第一个（也是当前唯一一个）注册的 PreToolUse hook，所以它最先执行、最先有机会短路。约定上否决型 hook 应排在观察型 hook 之前，以保证否决第一时间生效。但如 Q2 所述，若想让日志 hook 观察到被否决的调用，反而要把它注册在权限之前——两者天然冲突，需按业务取舍。总线本身不强制任何顺序约定，顺序是装配侧（`app.py`）的责任。

**Q4：权限为什么做成一个 PreToolUse hook，而不是循环里独立的机制？**

因为权限校验的语义恰好是"工具调用前可否决"，与 PreToolUse 的契约（`(tool_call) -> str|None`，非 None 即拒绝）完全吻合。把它做成独立机制意味着循环要多认一种挂载点、多一条分支、多一份概念负担，而收益为零——它干的事 PreToolUse 已经能干。复用总线后，循环只认 `pre_tool_use` 这一个钩子，权限和日志在它眼里是同一种东西。更关键的是**可扩展性**：将来要加"审批"、"配额"、"敏感操作二次确认"，全都注册成 PreToolUse hook 即可，循环一行不改。这就是把"横切关注点"统一成"事件回调"的收益。

**Q5：PreToolUse 和 PostToolUse 的本质区别是什么？**

三点。第一，**时机**：PreToolUse 在 `registry.dispatch` 之前触发（`loop.py:68-73`），能拦截；PostToolUse 在 dispatch 之后触发（`loop.py:78-82`），只能观察。第二，**返回值的用途**：PreToolUse 的非 None 返回被循环当成拒绝原因、用来跳过 dispatch 并造 `is_error=True` 的结果（`loop.py:74-75`）；PostToolUse 的返回值循环**根本不接收**（`loop.py:80` 没有赋值），所以它的短路语义对循环无影响。第三，**信息视野**：PreToolUse 只看到 `tool_call`（要调什么），PostToolUse 还看到 `result`（含 `is_error`，调出来什么）。所以 PreToolUse 适合"门禁"，PostToolUse 适合"事后审计/遥测"。

**Q6：hook 抛异常会怎样？会把整个 agent 卡死吗？**

不会。循环在每一个挂载点都包了 try/except（`loop.py:36-39`、`loop.py:47-49`、`loop.py:57-60`、`loop.py:69-73`、`loop.py:78-82`）。对 PreToolUse，hook 抛异常时会打印 `[warn] pre_tool_use hook failed: ...` 到 stderr，并把 `denied` 复位为 `None`（`loop.py:71-73`），于是工具**照常执行**——hook 故障降级为"没有这个 hook"，而不是把 agent 卡死或误放行。这是一种明确的取舍：权限 hook 挂了不会变成"全放行"（因为复位成 None 等于不否决，但工具本身仍受 `Registry.dispatch` 的异常保护），而是变成"循环继续跑、该工具该执行执行"。代价是 hook 失效可能静默——所以警告打到 stderr 而非吞掉。

**Q7：HookBus 和装饰器/中间件模式相比，为什么选事件总线？**

装饰器模式的问题是**嵌套层级会随机制数线性增长**，且顺序由装饰者决定、调用方难以一眼看清；中间件（洋葱模型）同样要构造一长串包装链，且每一层都得显式调 `next()`。事件总线的优势是**扁平**：所有 hook 平等地挂在事件名下，循环只 `trigger` 一次，hook 之间不互相调用、不存在"忘记调 next 导致链路断裂"的问题。代价是 hook 之间无法直接通信、无法做"预处理→核心→后处理"的洋葱式环绕（中间件能做到）。对 OtterCode 的需求（权限否决、日志、遥测这些彼此正交的横切关注点），扁平总线比洋葱中间件更轻、更不容易出错。环绕式需求（如 `llm_call_wrapper` 包住整个 LLM 调用）则用循环的另一个挂载点单独处理，不硬塞进总线。

**Q8：我想加一个自定义 hook（比如每次工具调用后写审计日志），怎么做？**

三步。第一，写一个签名匹配事件的回调：审计日志要走 PostToolUse，所以回调签名是 `(tool_call, result)`，例如 `def audit(tc, result): log.write(tc.name, result.is_error)`。第二，在装配侧（`app.py` 的 `if config.enable_hooks ...` 块内）拿到 `hook_bus` 后 `hook_bus.register("PostToolUse", audit)`。第三，确保 `config.enable_hooks=True`（或 `enable_permissions=True`，因为 `app.py:69` 是 `or`，二者任一为真都会建 `hook_bus` 并把 `as_post_tool_use()` 接上循环）。注册顺序上，PostToolUse 的返回值循环不用，所以审计 hook 排前排后都行；但如果它返回了非 None，会短路掉它后面的 PostToolUse hook——所以纯观察型 hook 建议返回 `None`，避免意外短路。注意：如果要监听 `UserPromptSubmit` / `Stop`，当前循环还没有对应 trigger 点，需要先在 `loop.py` 加 `trigger` 调用，这正是 `EVENTS` 预留这两个名字的用意。
