# 11 · Error Recovery —— 错误不是终点是重试的起点

> 一句话定位：`llm_call_wrapper` 包住 LLM 调用。重试瞬态错误、`prompt_too_long` 反应式压缩。

## 一、整体架构定位

OtterCode 的 `AgentLoop` 是不可变内核：调 LLM、派发工具、回填结果。一旦 LLM 调用失败——限流（429）、过载（529/overloaded）、超时（timeout）或上下文超长（`prompt_too_long`）——朴素实现会让异常直接穿透 `run()`，整个对话循环崩掉。Error Recovery 模块（mechanism s11）要解决的就是：**LLM 调用失败不该是循环的终点，而该是重试/压缩的起点**。

它的接入方式不是改循环控制流，而是注入第 6 个挂载点 `llm_call_wrapper`，把 `client.create` 整个包起来。失败时由 wrapper 自己决定：重试、压缩消息，还是放行异常。循环本身一行不改。

- 循环侧挂载点：`ottercode/core/loop.py:44-51`（`if self.llm_call_wrapper:` 分支）
- 装配侧注入：`ottercode/cli/app.py:78-81`（`enable_error_recovery` 开启时构造 wrapper）
- 模块实现：`ottercode/errors.py`

它是 Phase 3 机制，默认关闭（`ottercode/core/config.py:25` `enable_error_recovery: bool = False`，环境变量 `OTTER_ENABLE_ERROR_RECOVERY`，`config.py:39`），保证零回归。

## 二、核心数据结构

```python
# ottercode/errors.py:5-7
@dataclass
class RecoveryState:
    recovery_count: int = 0
```

`RecoveryState` 只有一个字段 `recovery_count`，累计本次会话触发恢复（重试或压缩）的次数，纯粹用于可观测。早期版本还带 `has_escalated` 和 `current_model` 两个字段（见第五节"已移除的死代码"），现已删除。

```python
# ottercode/errors.py:10-13
def is_prompt_too_long_error(e: Exception) -> bool:
    msg = str(e).lower()
    return ("too long" in msg or "context_length_exceeded" in msg
            or "context window" in msg)
```

字符串匹配三类常见措辞。不同后端（Anthropic/OpenAI）报上下文超长时措辞不一，这里取并集兜底。测试 `tests/test_error_recovery.py:22-26` 验证 `"prompt is too long"`、`"context_length_exceeded"`、`"maximum context window reached"` 命中，`"network error"` 不命中。

```python
# ottercode/errors.py:16-29
def is_transient(e: Exception) -> bool:
    """Return True for transient errors worth retrying (rate-limit / overloaded /
    timeout-style), False for non-transient 4xx auth/bad-request errors.

    Auth/bad-request markers take precedence: an error mentioning both a rate
    marker and an auth marker is treated as non-transient (not retried).
    """
    msg = str(e).lower()
    non_transient_markers = ["401", "403", "400", "invalid", "auth"]
    if any(m in msg for m in non_transient_markers):
        return False
    transient_markers = ["429", "rate", "overloaded", "529", "timeout",
                         "temporal", "connection"]
    return any(m in msg for m in transient_markers)
```

关键点是**优先级**：先查 `non_transient_markers`（`errors.py:24-26`），命中任意一个就直接返回 `False`。也就是说一条同时含 "429" 和 "auth" 的错误会被判为非瞬态、不重试。这是有意的保守策略——认证类错误重试多少次都不会变好，宁可放过也不要无谓轰炸 API。测试 `tests/test_error_recovery.py:68-76` 覆盖了 429/overloaded/timeout/connection 为 `True`，401/403/400/invalid 为 `False`。

```python
# ottercode/errors.py:32-34
def reactive_compact(messages: list) -> list:
    tail = messages[-5:]
    return [{"role": "user", "content": "[Reactive compact] earlier history trimmed."}] + list(tail)
```

反应式压缩：丢弃前面所有历史，只保留末 5 条，并在最前面插一条 marker 占位消息告诉模型"早期历史已被裁剪"。返回的是新列表，但调用方用 `messages[:] = ...` 原地替换（见下节）。测试 `tests/test_error_recovery.py:29-34` 验证 10 条消息压缩后 `len(out) <= 6`（marker + 末 5），且 `out[-1] == "9"`。

```python
# ottercode/errors.py:37-65
def make_llm_call_wrapper(state: RecoveryState, max_retries: int = 3):
    """Return an llm_call_wrapper(call_fn, messages) -> Response with retry +
    reactive compaction.

    Only transient errors (rate-limit/overloaded/timeout) and prompt-too-long
    errors are retried; non-transient errors (auth, bad request) re-raise
    immediately. prompt_too_long triggers one reactive compaction.
    """
    def llm_call_wrapper(call_fn, messages):
        attempts = 0
        compacted = False
        while True:
            ...
    return llm_call_wrapper
```

工厂函数，返回闭包 `llm_call_wrapper(call_fn, messages)`。`max_retries` 默认 3（`errors.py:37`）。`compacted` 是闭包局部标志，保证反应式压缩只做一次。

## 三、核心代码讲解

`make_llm_call_wrapper` 返回的 `llm_call_wrapper(call_fn, messages)` 是整个模块的心脏（`errors.py:46-65`）。它是一个 `while True` 重试循环，四条分支：

```python
# ottercode/errors.py:46-65
def llm_call_wrapper(call_fn, messages):
    attempts = 0
    compacted = False
    while True:
        try:
            return call_fn(messages)                       # ① 成功直接返回
        except Exception as e:
            # ② 非瞬态且非 prompt_too_long → 立即 raise，不重试（401/400/403）
            if not is_transient(e) and not is_prompt_too_long_error(e):
                raise                                       # errors.py:54-55
            attempts += 1                                   # errors.py:56
            state.recovery_count += 1                       # errors.py:57
            # ③ prompt_too_long 且没压缩过 → 原地压缩，重试（仅一次）
            if is_prompt_too_long_error(e) and not compacted:
                messages[:] = reactive_compact(messages)    # errors.py:59
                compacted = True                            # errors.py:60
                continue                                    # errors.py:61
            # ④ 瞬态错误重试到 max_retries 上限 → raise
            if attempts > max_retries:
                raise                                       # errors.py:62-63
            time.sleep(0.01 * attempts)                     # errors.py:64 线性退避
```

逐条拆解：

- **① 成功**（`errors.py:51`）：`call_fn(messages)` 正常返回 Response，直接 `return`，循环退出。
- **② 非瞬态、非超长 → 立即放行**（`errors.py:54-55`）：401/403/400/invalid/auth 类错误，重试无意义，`raise` 把异常抛给上层。注意这条**在 `attempts += 1` 之前**，所以 `recovery_count` 不会增加——测试 `tests/test_error_recovery.py:88-89` 断言 401 时 `client.calls == 1` 且 `state.recovery_count == 0`。
- **③ `prompt_too_long` → 压缩一次重试**（`errors.py:58-61`）：上下文超长不是后端故障，而是消息太长，重试同一个 payload 没用，必须先缩。`messages[:] = reactive_compact(messages)` 原地替换列表内容（这样循环外部的 `messages` 引用也能看到压缩后的版本），置 `compacted = True`，`continue` 回到 `while True` 顶重试。`compacted` 标志保证只压一次——若压缩后仍超长，会落到分支 ④ 按 `max_retries` 限界 raise。
- **④ 瞬态错误 → 有限重试**（`errors.py:56-57, 62-64`）：`attempts` 自增、`recovery_count` 自增，超过 `max_retries` 就 `raise`，否则 `time.sleep(0.01 * attempts)` 线性退避后重试。退避非常轻（第 3 次仅睡 30ms），因为这里主要防瞬时尖刺，不做长退避。

一个微妙的顺序问题值得注意：分支 ③ 的压缩**不检查 `attempts > max_retries`**。也就是说，即便已经重试很多次，只要还没压缩过且错误是 `prompt_too_long`，就先压一次再重试。压缩是"一次性特殊补救"，不计入普通重试预算；只有压缩后仍失败，才回到 ④ 的限界判定。

## 四、llm_call_wrapper 挂载点

`llm_call_wrapper` 是循环的第 6 个挂载点，包住 `client.create`。在 `AgentLoop.run()` 中：

```python
# ottercode/core/loop.py:41-51
def call_fn(msgs):
    return self.client.create(msgs, self.system, self.registry.specs())

if self.llm_call_wrapper:
    try:
        response = self.llm_call_wrapper(call_fn, messages)   # loop.py:46
    except Exception as e:
        print(f"[warn] llm_call_wrapper hook failed: {e}", file=sys.stderr)
        response = call_fn(messages)                          # loop.py:49 兜底直连
else:
    response = call_fn(messages)                              # loop.py:51 未启用直连
```

- `call_fn` 是 `lambda m: client.create(m, system, specs())` 的具名等价（`loop.py:41-42`），即"真正调 LLM"的最小动作。wrapper 拿到它，决定何时调用、失败怎么办。
- `llm_call_wrapper` 为 `None`（未启用）时，`else` 分支直接 `call_fn(messages)`，零开销、零行为变化——这就是"Phase 3 默认 False，零回归"的落点。
- 启用后，wrapper 接管调用。注意 `loop.py:45-49` 还有一层 `try/except` 兜底：**若 wrapper 自身抛异常**，循环不会立刻死，而是打印告警后回退到直接 `call_fn(messages)`（`loop.py:49`）。这层兜底的意义见第六节 Q8。

装配侧在 `build_agent` 里：

```python
# ottercode/cli/app.py:78-81
if config.enable_error_recovery:
    from ottercode.errors import RecoveryState, make_llm_call_wrapper
    state["recovery"] = RecoveryState()
    llm_call_wrapper = make_llm_call_wrapper(state["recovery"])
```

构造一个 `RecoveryState` 存进 `state["recovery"]`（供外部观测 `recovery_count`），用它造出 wrapper，最后在 `app.py:123-126` 传给 `AgentLoop(..., llm_call_wrapper=llm_call_wrapper)`。wrapper 闭包捕获了 `state`，所以每次重试都能累加 `recovery_count`。

## 五、关键设计决策

1. **`is_transient` 分类器只重试真正可恢复的错误。** 只认 429/rate/overloaded/529/timeout/temporal/connection（`errors.py:27-28`），且非瞬态标记优先（`errors.py:24-26`）。401/403/400/invalid/auth 一律不重试。这是 `dea0c25` "fix(errors): drop inert fallback-model path and retry only transient errors" 引入的修复——在那之前所有异常都被无差别重试，401 会白白烧掉 `max_retries` 次配额。修复后 401 立即 raise，测试 `test_wrapper_does_not_retry_non_transient_auth_error` 断言 `client.calls == 1`。

2. **反应式压缩只做一次。** `compacted` 闭包标志（`errors.py:48, 60`）保证 `prompt_too_long` 只触发一次 `reactive_compact`。原因：压缩是"丢弃历史"的破坏性操作，反复压只会反复丢同一段历史、最后还是只剩末 5 条，没有额外收益；若压缩一次后仍超长，说明末 5 条本身就超限，再压也无解，应该交给 ④ 的 `max_retries` 限界 raise，让上层处理。

3. **`max_retries` 限界防死循环。** `while True` 必须有出口，`attempts > max_retries`（`errors.py:62-63`）就是那条出口。瞬态错误重试到上限就 raise，不会无限打 API。退避用 `time.sleep(0.01 * attempts)`（`errors.py:64`），线性、极轻，定位是防尖刺而非防限流风暴。

4. **`reactive_compact` 保留末 5 条 + marker。** `messages[-5:]` 保留最近的对话上下文（通常是当前任务最相关的几轮），前面塞一条 `[Reactive compact] earlier history trimmed.` marker（`errors.py:33-34`）告诉模型历史被裁了，避免模型困惑于"为什么突然没了前文"。用 `messages[:] = ...` 原地替换（`errors.py:59`）而非 `messages = ...`，确保循环外部持有的列表引用能看到压缩结果。

5. **非瞬态检查在计数之前。** `errors.py:54-55` 的 raise 早于 `attempts += 1`/`recovery_count += 1`，所以认证类失败既不消耗重试预算，也不污染 `recovery_count`——这个计数器只反映"真正尝试过恢复"的次数。

6. **已移除的死代码：fallback-model 路径。** 早期 `make_llm_call_wrapper(state, primary_model, fallback_model, max_retries=3)` 带模型降级逻辑：`RecoveryState` 有 `has_escalated`、`current_model` 字段，重试耗尽后执行 `state.current_model = fallback_model; state.has_escalated = True; attempts = 0; continue`。但 `call_fn` 是 `lambda m: client.create(m, system, specs())`，**从来不读 `state.current_model`**——写进去的值没有任何消费者，是纯 write-only 死代码，降级根本不会发生。`dea0c25` 把 `primary_model`/`fallback_model` 参数、`has_escalated`/`current_model` 字段和那段 inert 分支一并删除，`make_llm_call_wrapper` 签名简化为 `(state, max_retries=3)`。同系列清理还有 `539e00e` 移除了未使用的 `PROMPT_TOO_LONG_MARKERS` 常量。教训：review 时要区分"写了状态"和"状态被消费"，write-only 字段是负债。

## 六、面试可能问到的问题

**Q1：为什么用 `llm_call_wrapper` 这个挂载点，而不是直接改 `AgentLoop.run()` 的循环逻辑加 try/except？**
因为 `AgentLoop` 的设计契约是"不可变内核，机制靠挂载点接入"。`run()` 的控制流（调 LLM → 派发工具 → 回填 → 判停）对所有机制都是共享的底座，一旦往里塞错误恢复的 if/else，就和重试策略、压缩策略耦合死，别的机制（hooks、permissions）也难再扩展。`llm_call_wrapper` 把"调 LLM"抽象成一个可替换的动作（`call_fn`），恢复逻辑全在 wrapper 闭包里，循环只负责"调用它"。这样恢复策略可以独立演进、独立测试（`tests/test_error_recovery.py` 全程不碰 `AgentLoop`），未启用时 `else` 分支零开销。这是把横切关注点从核心流程里剥出来的标准做法。

**Q2：transient 和 `prompt_too_long` 怎么区分？它们的处理路径有何不同？**
两者靠字符串匹配分类：`is_transient`（`errors.py:16-29`）匹配 429/rate/overloaded/529/timeout 等"后端临时不可用"措辞；`is_prompt_too_long_error`（`errors.py:10-13`）匹配 too long/context_length_exceeded/context window。处理路径本质不同：瞬态错误是"同样的请求稍后能成"，所以直接重试同一个 `messages`；`prompt_too_long` 是"请求本身太大，重试同样的 payload 一定还会超长"，所以必须先 `reactive_compact` 缩小 payload 再重试。代码里 ② 分支先做 `not is_transient and not is_prompt_too_long` 联合判断决定是否立即 raise（`errors.py:54`），③ 分支单独判 `is_prompt_too_long and not compacted` 决定是否压缩（`errors.py:58`），两条路径互不干扰。

**Q3：为什么 401 不能重试？**
401 是认证失败——API key 错误或过期。这是确定性的客户端错误，不重试多少次结果都一样，重试只会无谓消耗配额、延长用户等待、还可能触发风控。`is_transient` 把 401/403/400/invalid/auth 列入 `non_transient_markers` 且**优先判定**（`errors.py:24-26`），命中即返回 `False`，于是 ② 分支立即 raise。测试 `test_wrapper_does_not_retry_non_transient_auth_error` 明确断言 401 时 `client.calls == 1`（只调一次，零重试）、`recovery_count == 0`（不算恢复）。这条规则是 `dea0c25` 才加上的——之前 401 也会被重试到 `max_retries`，是真实的资源浪费 bug。

**Q4：`reactive_compact` 为什么只压一次？**
两个原因。第一，压缩是破坏性的——它丢弃前面所有历史只留末 5 条（`errors.py:33-34`）。反复压缩没有增量收益：第二次压的还是那同一批末 5 条，结果不变。第二，若压缩一次后仍报 `prompt_too_long`，说明问题不在历史长度，而在**末 5 条本身**就超限（比如单条用户消息贴了巨量代码），再压历史无解。此时应交给 ④ 的 `max_retries` 限界 raise，让上层（或用户）介入。`compacted` 标志（`errors.py:48, 60`）就是这条"一次性"语义的守卫。注意压缩分支在 `attempts > max_retries` 检查之前（`errors.py:58` 先于 `errors.py:62`），所以"第一次压缩"是优先于重试预算的特殊补救。

**Q5：`max_retries` 用尽怎么办？**
`errors.py:62-63` 的 `if attempts > max_retries: raise` 把异常重新抛出 wrapper。在 `AgentLoop.run()` 里，这层异常被 `loop.py:45-49` 的 `try/except` 接住，打印 `[warn] llm_call_wrapper hook failed: ...`，然后**回退到直接 `call_fn(messages)`**（`loop.py:49`）。注意这次回退调用**没有再包 try/except**，所以如果底层错误持续存在（比如服务真的挂了），`call_fn` 会再次 raise 并穿透 `run()`，循环这一轮以异常终止。也就是说"用尽重试"不会让循环卡死或静默吞错，而是尽力试一次裸调用后，把真实错误暴露给调用方。

**Q6：`reactive_compact` 保留哪些消息？为什么是末 5 条？**
保留 `messages[-5:]`，即最近的 5 条消息（`errors.py:33`），加一条置顶的 marker 占位消息。选末 5 条是因为对话最近的几轮通常承载了当前任务的核心上下文（最新用户指令、最近工具结果、助手最新决策），丢掉早期历史对"继续当前任务"伤害最小。marker `[Reactive compact] earlier history trimmed.`（`errors.py:34`）是给模型的语义提示，避免它因前文突然消失而困惑或幻觉"前面的内容"。测试 `test_reactive_compact_keeps_tail` 用 10 条消息验证压缩后 `len(out) <= 6`（marker + 末 5）且最后一条仍是原来的 `"9"`。

**Q7：反应式 `reactive_compact` 和 `pre_turn` 的 context compact 有什么区别？**
两者都压缩历史，但触发时机和性质完全不同。`pre_turn` 的 compact（`enable_compact`，`app.py:45-47`）是**主动/预防式**的：每个 turn 调 LLM 之前先检查，预期会超长就提前压缩，是"先量后裁"的前置守门。`reactive_compact` 是**反应式**的：只有真的收到 `prompt_too_long` 错误才触发（`errors.py:58`），是"撞了墙才裁"的后置补救。预防式优先级更高、更平滑（用户无感），反应式是兜底——万一预防式没拦住（比如单条消息就超限，或后端 token 估算和本地不一致），反应式还能救一次。两者互补：预防式尽量不撞墙，反应式保证撞墙了不死。

**Q8：wrapper 抛异常会崩循环吗？**
有兜底，但不会静默吞错。`loop.py:44-49` 对 wrapper 调用包了 `try/except`：wrapper 抛异常时，循环打印告警，回退到直接 `call_fn(messages)`（`loop.py:49`）。这层兜底主要防"wrapper 自身有 bug"——比如 `is_transient`/`reactive_compact` 内部意外抛异常，此时回退裸调用能让这一 turn 继续跑下去，降级而非崩溃。但要注意一个微妙后果：对于持续性错误（如 401），wrapper 内部已经调过一次 `call_fn` 然后 raise，兜底又调一次 `call_fn`，会再 raise 并穿透 `run()`——所以硬错误最终仍会冒出来，只是中间多了一次裸调用、多打一行告警。换句话说，这层 try/except 是"尽力保活单 turn，但绝不吞掉真错误"。
