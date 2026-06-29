# 16 · Team Protocols —— 队友间约定

> 一句话定位：队友间用固定的请求-回复格式沟通。关机握手 + 计划审批两个协议。

## 一、整体架构定位

Team Protocols 解决的核心问题是「自由消息无法可靠协调」。`MessageBus`（`ottercode/team/mailbox.py:8`）只提供最朴素的收发：一条消息就是 `{from, to, content, type, ts, metadata}`（`mailbox.py:18-21`），谁发、谁收、说什么都由调用方自由填写。当 lead 想对 teammate 说「请你关机」或「请你交一份计划等我审批」时，光发一句话是不够的——lead 需要知道对方**有没有照办**、**结果是被批准还是被驳回**，并且要在多条并发消息里**把回复和当初的请求对应起来**。裸邮箱做不到这点：它没有请求状态、没有回复匹配、没有「已处理/未处理」的概念。

协议层就是在邮箱之上加一层「请求-回复状态机」。`ProtocolManager`（`ottercode/team/protocols.py:21`）持有一个 `pending` 字典，每发出一个需要回复的请求就记一条 `ProtocolState`，回复回来时按 `request_id` 找回这条状态并推进。这样就把「发消息」升级成了「发起协议、等待响应、闭环」。

OtterCode 当前实现了两个协议：

1. **shutdown（优雅关机握手）**：lead 想让 teammate 退出时，不能直接 kill——teammate 可能正在写文件、持有 worktree。lead 发 `shutdown_request`，teammate 收到后回 `shutdown_response` 表示已优雅退出，lead 据此把请求标记完成。
2. **plan_approval（计划提交审批）**：teammate 干活前先把计划交 lead 审，lead 批了才继续。teammate 发 `plan_approval_request`，lead 用 `review_plan` 回 `plan_approval_response`（approve/reject）。

`ProtocolManager` 本身不跑线程、不调 LLM，它只是「发请求时记账、收回复时销账」的薄壳，真正的收发仍走 `MessageBus`，执行仍交给 agent 主循环。

## 二、核心数据结构

### 2.1 ProtocolState

一条协议请求的全部状态就是一个 dataclass（`ottercode/team/protocols.py:11-18`）：

```python
@dataclass
class ProtocolState:
    request_id: str
    type: str          # shutdown | plan_approval
    sender: str
    target: str
    status: str = "pending"   # pending | approved | rejected
    payload: str = ""
```

- `request_id`：协议实例的唯一键，由 `_new_request_id()` 生成 `req_` + 6 位零填充随机数（`protocols.py:7-8`），贯穿请求和回复（塞进消息 `metadata`）。
- `type`：协议种类，只有两个取值 `shutdown` / `plan_approval`（`protocols.py:14`）。区分不同协议走不同处理路径。
- `sender` / `target`：请求发起方与目标方。注意 shutdown 协议里 `sender="lead"`、`target=teammate`（`protocols.py:28`）；plan_approval 里 `sender` 是交计划的 teammate、`target="lead"`（`protocols.py:38`）——方向相反，因为两个协议的发起者不同。
- `status`：状态机字段，初值 `pending`（`protocols.py:17`），回复到达后翻成 `approved` 或 `rejected`。
- `payload`：附加载荷。plan_approval 用它存计划正文（`protocols.py:38` 传 `payload=plan`）；shutdown 不用，留空。

### 2.2 ProtocolManager

管理器状态极简（`ottercode/team/protocols.py:21-24`）：

```python
class ProtocolManager:
    def __init__(self, bus: MessageBus):
        self.bus = bus
        self.pending: dict[str, ProtocolState] = {}
```

- `bus`：底层消息总线，所有收发都委托给它。
- `pending`：`request_id -> ProtocolState` 的待处理表，是协议状态机的全部存储。没有持久化、没有索引，纯内存 dict。

`_new_request_id()`（`protocols.py:7-8`）是唯一的状态生成器，`request_shutdown`、`submit_plan` 各调一次：

```python
def _new_request_id() -> str:
    return f"req_{random.randint(0, 999999):06d}"
```

6 位十进制、零填充、`req_` 前缀，作用域内冲突概率极低，足够单进程协调使用。

## 三、核心代码讲解

### 3.1 shutdown 协议流

**① lead 发起请求** —— `request_shutdown`（`ottercode/team/protocols.py:26-31`）：

```python
def request_shutdown(self, teammate: str) -> str:
    req_id = _new_request_id()
    self.pending[req_id] = ProtocolState(req_id, "shutdown", "lead", teammate)
    self.bus.send("lead", teammate, "Please shut down gracefully.",
                  "shutdown_request", {"request_id": req_id})
    return req_id
```

先生成 `req_id`，立即在 `pending` 记一条 `ProtocolState`（type=shutdown，status=pending），再通过 `bus.send` 把 `shutdown_request` 发给 teammate，`request_id` 放进 `metadata`。注意它是**先记账再发消息**——保证哪怕 teammate 回得极快，`pending` 里也已有对应条目可匹配。

**② teammate 响应** —— 这一步不在 `protocols.py` 内，而在 `board.idle_poll`（`ottercode/team/board.py:29-34`）。teammate 轮询收件箱，识别到 `type == "shutdown_request"` 后，回一条 `shutdown_response`：

```python
if msg.get("type") == "shutdown_request":
    bus.send(name, "lead", "Shutting down gracefully.",
             "shutdown_response",
             {"request_id": (msg.get("metadata") or {}).get("request_id", ""),
              "approve": True})
    return "shutdown"
```

teammate 把原 `request_id` 透传回 `metadata`，并带 `approve: True`，然后返回 `"shutdown"` 让上层退出循环——这就是「优雅」二字：先回信再退。

**③ lead 收回复闭环** —— `route_response`（`ottercode/team/protocols.py:52-62`）在 lead 侧处理收到的 `shutdown_response`，按 `request_id` 找到 `pending` 里的状态，把 `status` 从 `pending` 推进到 `approved`。详见 3.3。

### 3.2 plan_approval 协议流

**① lead 索要计划** —— `request_plan`（`ottercode/team/protocols.py:33-34`）：

```python
def request_plan(self, teammate: str, task: str) -> None:
    self.bus.send("lead", teammate, f"Please submit a plan for: {task}", "message")
```

这里**只发一条普通 `message`，不创建 `pending`、不生成 `request_id`、返回 `None`**。原因是「索要计划」本身不需要被匹配闭环——它只是个触发动作，真正需要状态机的是后面 teammate 交上来的那份计划。这是它与 `request_shutdown` 的关键区别。

**② teammate 提交计划** —— `submit_plan`（`ottercode/team/protocols.py:36-41`）：

```python
def submit_plan(self, sender: str, plan: str) -> str:
    req_id = _new_request_id()
    self.pending[req_id] = ProtocolState(req_id, "plan_approval", sender, "lead", payload=plan)
    self.bus.send(sender, "lead", plan, "plan_approval_request",
                  {"request_id": req_id})
    return req_id
```

teammate 生成新的 `req_id`，记一条 `ProtocolState`（type=plan_approval，sender=自己，target=lead，payload=计划正文），发 `plan_approval_request` 给 lead。注意此时 `request_id` 的「请求方」其实是 teammate——是它在等 lead 的审批结果。

**③ lead 审批** —— `review_plan`（`ottercode/team/protocols.py:43-50`）：

```python
def review_plan(self, request_id: str, approve: bool, feedback: str = "") -> str:
    state = self.pending.get(request_id)
    if not state or state.type != "plan_approval":
        return f"No pending plan_approval {request_id}"
    state.status = "approved" if approve else "rejected"
    self.bus.send("lead", state.sender, feedback, "plan_approval_response",
                  {"request_id": request_id, "approve": approve})
    return f"Plan {request_id} {'approved' if approve else 'rejected'}"
```

lead 按 `request_id` 取出状态，做两道校验：找不到、或 `type != "plan_approval"` 都直接返回错误串、不动作（`protocols.py:45-46`，防止拿 shutdown 的 id 来审计划）。校验通过后**直接把 `status` 改成 approved/rejected**，再发 `plan_approval_response` 给原提交者，回执里带 `approve` 标志和 `request_id`。与 shutdown 不同，plan_approval 的状态推进由 `review_plan` 主动完成，不依赖 `route_response`。

### 3.3 route_response：通用回复路由

`route_response`（`ottercode/team/protocols.py:52-62`）是协议层的「收件分拣器」，处理一切 `*_response` 后缀的入站消息：

```python
def route_response(self, msg: dict) -> bool:
    meta = msg.get("metadata", {}) or {}
    req_id = meta.get("request_id", "")
    msg_type = msg.get("type", "")
    if not req_id or not msg_type.endswith("_response"):
        return False
    state = self.pending.get(req_id)
    if not state or state.status != "pending":
        return False
    state.status = "approved" if meta.get("approve") else "rejected"
    return True
```

逻辑四步：

1. 取 `metadata.request_id` 和 `msg.type`（`protocols.py:53-55`）。
2. **后缀门**：`request_id` 为空或 `type` 不以 `_response` 结尾 → 直接 `return False`（`protocols.py:56-57`）。这一步把所有请求类消息（`shutdown_request`、`plan_approval_request`）和普通 `message` 都挡在外面，只放行响应类。
3. **匹配门**：在 `pending` 里找状态；找不到、或 `status != "pending"` → `return False`（`protocols.py:58-60`）。后者是防重复响应的关键——已经 approved/rejected 的请求不再被二次处理。
4. **推进**：按 `metadata.approve` 把 `status` 翻成 `approved`/`rejected`，`return True`（`protocols.py:61-62`）。

shutdown 协议的闭环就走这条路：teammate 回的 `shutdown_response` 命中后缀门、匹配到 `request_shutdown` 留下的 pending 状态、推进为 approved。`route_response` 是**类型无关**的——它只认 `request_id` + `_response` 后缀 + pending 状态，不校验 `state.type` 和 `msg_type` 是否对应（见第五节已知局限）。

## 四、请求-回复匹配

匹配机制的核心是 **`request_id` 贯穿请求与回复，且只放在 `metadata` 里**。

- **请求侧**：`request_shutdown`（`protocols.py:30`）和 `submit_plan`（`protocols.py:40`）发送时，都把 `request_id` 塞进 `bus.send` 的 `metadata` 参数。`MessageBus.send`（`mailbox.py:16-21`）会把它原样写进消息的 `metadata` 字段。
- **回复侧**：teammate 在 `board.idle_poll`（`board.py:32`）从入站 `shutdown_request` 的 `metadata` 里取出 `request_id`，透传进 `shutdown_response` 的 `metadata`；`review_plan`（`protocols.py:49`）同理把 `request_id` 写进 `plan_approval_response`。`request_id` 在两侧是同一个字符串，不重新生成。
- **匹配**：`route_response` 用 `meta.get("request_id")` 作 key 查 `pending`（`protocols.py:54,58`）。`pending` 是 `request_id -> ProtocolState` 的 dict，O(1) 命中。
- **后缀过滤**：`route_response` 只处理 `type` 以 `_response` 结尾的消息（`protocols.py:56`）。`shutdown_request` / `plan_approval_request` 这类请求消息即使带了 `request_id` 也会被挡掉——请求不该被当响应处理。
- **防重复**：匹配到状态后还要查 `status != "pending"`（`protocols.py:59`）。同一个 `request_id` 的回复若来两次，第一次把 pending 翻成终态，第二次因 `status` 已不是 pending 而被拒绝，避免重复推进。

注意 plan_approval 的状态推进有两条潜在路径：`review_plan` 主动改 `status`（`protocols.py:47`），以及它发出的 `plan_approval_response` 若被 `route_response` 再次匹配。由于 `review_plan` 已把 `status` 改成终态，`route_response` 的 pending 检查会令二次匹配成为 no-op——两条路径不会冲突。

## 五、关键设计决策

1. **`request_id` 用 6 位随机零填充串**（`protocols.py:8`）：`req_{random.randint(0, 999999):06d}`。不用自增计数器是因为协议管理器无持久化、无跨进程共享状态，随机串足够避免单进程内冲突，且无需维护计数器。代价是理论上（百万分之一量级）可能撞号，但单进程协调场景可接受。

2. **用 `type` 字段区分协议而非子类化**（`protocols.py:14`）：`ProtocolState` 是单一 dataclass，`type` 取 `shutdown` / `plan_approval`。好处是 `pending` 表统一、`route_response` 可类型无关地通用匹配；代价是协议特有逻辑散在 `ProtocolManager` 的方法里，靠 `review_plan` 里的 `state.type != "plan_approval"`（`protocols.py:45`）这种运行时检查来分流。

3. **`status` 三态状态机**（`protocols.py:17`）：`pending -> approved | rejected`。没有 `timeout` / `cancelled` 状态——协议层不主动超时，请求若永远不回复就永远停在 `pending`（见已知局限）。

4. **`route_response` 用类型后缀匹配而非显式类型表**（`protocols.py:56`）：`msg_type.endswith("_response")` 是字符串约定。新增协议只要遵守「响应消息名以 `_response` 结尾、`request_id` 放 metadata」的约定就能复用 `route_response`，扩展成本低。但这是隐式契约，没有编译期保障。

5. **`request_plan` 不创建 pending**（`protocols.py:33-34`）：索要计划是普通消息，无 `request_id`、无状态。设计者认为「催交计划」不需要闭环——真正需要状态机的是 teammate 提交的那份计划（由 `submit_plan` 建账）。这避免了为单向通知也建一条永不关闭的 pending。

6. **先记账再发消息**：`request_shutdown`（`protocols.py:28-30`）和 `submit_plan`（`protocols.py:38-40`）都是先写 `pending` 再 `bus.send`。保证回复到达时状态一定已存在，消除「消息已发但状态未写」的窗口。

**已知局限**：

- **`route_response` 不交叉校验 response-type 与 request-type**（`protocols.py:52-62`）。它只查 `request_id` + `_response` 后缀 + `pending`，从不比对 `state.type` 和 `msg_type` 是否匹配。理论上一个 `shutdown` 请求的 `request_id` 若被塞进一条 `plan_approval_response`，`route_response` 也会照常推进状态。当前靠各协议方法各自发对后缀来保证不出错，但缺少防御性校验。
- **无超时、无重试、无持久化**：请求停留在 `pending` 没有任何回收机制；进程重启则 `pending` 全丢。协议层假设「对方最终会回」，适合受控团队环境，不适合不可靠网络。

## 六、面试可能问到的问题

**Q1：为什么要在邮箱（MessageBus）之上再加一层协议？邮箱本身不够用吗？**

邮箱只管「把一条 JSON 写进对方的 `.jsonl` 收件箱」（`mailbox.py:22-23`），它是无状态的单向投递。但协调动作需要的是**有状态的请求-回复**：lead 发了关机请求后，得能查到「这个请求对方回了没有、回的是同意还是拒绝」，并且要在多条混杂消息里把回复精准对应到原请求。裸邮箱没有请求登记、没有 `request_id` 关联、没有「已处理」标记。协议层用 `pending` 表 + `request_id` + 状态机补上这三件事，把「发消息」升级成「发起协议并闭环」。本质上是在不可靠/无状态通道之上叠加一层轻量会话状态。

**Q2：shutdown 和 plan_approval 两个协议分别解决什么问题？为什么不能用同一个协议？**

shutdown 解决「让对端安全退出」——lead 需要确认 teammate 已优雅关停（而不是被强杀丢数据），所以是 lead 发请求、teammate 回响应，方向 lead→teammate→lead。plan_approval 解决「对端干活前先过审」——teammate 主动交计划、lead 审批，方向 teammate→lead→teammate，发起方和响应方与 shutdown 正好相反。两者状态推进方式也不同：shutdown 靠 `route_response` 被动收回复推进；plan_approval 靠 `review_plan` 主动审批推进。用 `type` 字段区分（`protocols.py:14`），让单一 `ProtocolState` 复用，但处理逻辑各自独立。

**Q3：`request_id` 是如何把请求和回复匹配起来的？**

请求方生成 `request_id`（`protocols.py:7-8`，`req_`+6位随机），发请求时塞进消息 `metadata`（`protocols.py:30,40`），同时在本地 `pending` 表用这个 id 作 key 记一条 `ProtocolState`。回复方从入站消息的 `metadata` 里取出同一个 `request_id`，原样透传进回复消息的 `metadata`（`board.py:32`、`protocols.py:49`）。请求方收到回复后，`route_response` 用 `meta["request_id"]` 查 `pending`（`protocols.py:54,58`），O(1) 命中对应状态。`request_id` 在两侧是同一个字符串、不重新生成，这是匹配成立的唯一纽带。

**Q4：协议状态机有哪些状态？如何流转？**

三态：`pending`（初值，`protocols.py:17`）→ `approved` / `rejected`（终态）。`pending` 是请求已发出但回复未到的中间态。流转触发点有二：`review_plan` 直接把 `state.status` 设为 `approved`/`rejected`（`protocols.py:47`）；`route_response` 根据 `metadata.approve` 翻状态（`protocols.py:61`）。注意没有 `timeout`、`cancelled` 状态——不主动超时，请求可能永久停在 `pending`。且终态不可逆：一旦 approved/rejected，`route_response` 的 `status != "pending"` 检查会拒绝再次推进。

**Q5：重复响应如何被拒绝？**

`route_response` 匹配到状态后多查一道 `state.status != "pending"`（`protocols.py:59`）。第一次回复把 `pending` 翻成终态；同一 `request_id` 的回复若再来第二次，因状态已非 pending，直接 `return False` 不动作。对 plan_approval，`review_plan` 主动改状态后发出的 `plan_approval_response` 若被 `route_response` 二次匹配，也会被同一道检查拦下——两路径不冲突。这是用状态机实现幂等消费的典型手法。

**Q6：`route_response` 如何区分请求消息和响应消息？为什么不处理请求？**

靠 `msg_type.endswith("_response")` 后缀门（`protocols.py:56`）。`shutdown_request`、`plan_approval_request` 以 `_request` 结尾，被挡掉；只有 `*_response` 才进入匹配。不处理请求是因为请求的「建账」职责已在 `request_shutdown` / `submit_plan` 发送时完成——`route_response` 的定位是收件侧的回复分拣器，只负责推进状态，不负责发起协议。请求消息的处理在别处：如 teammate 侧由 `board.idle_poll`（`board.py:29`）识别 `shutdown_request` 并回信。

**Q7：为什么用「邮箱 + 协议」而不是直接函数调用？**

直接函数调用要求双方在同一进程、同时在线，且耦合调用栈（调用方阻塞等返回）。OtterCode 的 teammate 是独立 agent，可能跑在独立 worktree、有自己的 agent loop，lead 不能同步等它。邮箱（`MessageBus`，落盘 JSONL）提供异步解耦的投递，协议层在其上补足「请求-回复关联 + 状态闭环」，让双方各跑各的循环、靠 `request_id` 异步对账。代价是无法同步拿到返回值、需要轮询收件箱（`board.idle_poll`），换来了进程隔离与并发能力。

**Q8：协议失败（对方不回、进程崩了）怎么办？**

当前实现**不处理**。`pending` 表纯内存、无持久化，进程重启则所有未完成协议丢失；请求无超时机制，对方不回就永久停在 `pending`，既不重试也不告警。`route_response` 也只认 `request_id`，不校验 response-type 与 request-type 是否匹配（`protocols.py:52-62`），错配的响应也会被照常推进。这是已知局限——协议层假设团队环境受控、对端最终会回，适合单进程内的协调，不适合不可靠网络或需要容错的场景。若要加固，需补三件：超时回收（pending → cancelled）、落盘持久化、`route_response` 里加 `state.type` 与 `msg_type` 的交叉校验。
