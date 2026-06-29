# 15 · Agent Teams —— 异步邮箱通信

> 一句话定位：多 agent 通过 JSONL 邮箱异步通信。每个 agent 一个收件箱，send 追加、read_inbox 破坏性消费。

## 一、整体架构定位

OtterCode 走到“多 agent”这一步，首先要回答的问题不是“怎么分工”，而是“agent 之间怎么通信”。一个 lead agent 要能叫停某个 teammate、要能向它索要 plan、要能批准或驳回它的方案；反过来，teammate 要能把 plan 提交给 lead、要在收到停机指令后回一个确认。这些动作都是**跨进程、异步、单向**的——发出方不阻塞等回复，接收方在自己方便的时候去收。`MessageBus` 就是承载这一层通信的底座。

它的做法极其朴素：每个 agent 拥有一个 `.mailboxes/{agent}.jsonl` 文件作为收件箱，`send` 往收件人文件里**追加一行 JSON**，`read_inbox` 把整个文件读出来解析成消息列表然后**删掉文件**（破坏性消费），`peek` 不动文件只看“有没有信”。没有内存队列、没有 broker、没有网络层，就是文件系统上的 append + unlink。

这个底座上面架着两个真正的“团队机制”：

- **协议层**（`ottercode/team/protocols.py`）：`ProtocolManager` 把 shutdown / plan_approval 这类需要往返确认的对话封装成 request_id 驱动的状态机，靠 `metadata` 字段把 `request_id` 塞进消息里串起来（`protocols.py:30`、`protocols.py:40`、`protocols.py:49`）。
- **自治层 / 任务板**（`ottercode/team/board.py`）：`idle_poll` 让 teammate 在空闲时一边轮询自己的收件箱（`board.py:26`）一边扫描可领取的任务，收件箱里来了 `shutdown_request` 就优雅退出（`board.py:29-33`）。

也就是说，MessageBus 本身不“懂”团队协议，它只提供“把一条 JSON 从 A 送到 B、B 能一把取走”的最小能力。协议语义、自治节拍全部由上层用 `type` 和 `metadata` 两个字段约定出来。这种“通信底座 dumb、语义在上层”的分层，和 OtterCode 一贯的“循环不可变、机制挂上去”思路是一脉相承的。

## 二、核心数据结构

整个模块只有一个类、三个公开方法，定义在 `ottercode/team/mailbox.py`。

**`MessageBus`**（`ottercode/team/mailbox.py:8`）—— 通信底座本体。构造时接受一个可选的 `mailbox_dir`，不传就落到 `workdir() / ".mailboxes"`（`mailbox.py:9-10`），并立刻 `mkdir(parents=True, exist_ok=True)` 确保目录存在（`mailbox.py:11`）。`workdir()` 来自 `ottercode/paths.py:7-8`，是 OtterCode 全局工作目录，所以邮箱目录天然跟工作区绑定、可被多个进程看到。

```python
# ottercode/team/mailbox.py:9-11
def __init__(self, mailbox_dir: Path | None = None):
    self.dir = Path(mailbox_dir) if mailbox_dir else workdir() / ".mailboxes"
    self.dir.mkdir(parents=True, exist_ok=True)
```

**收件箱路径**：`_inbox(agent)` 把 agent 名字映射成文件路径（`mailbox.py:13-14`）。一个 agent 一个文件，文件名即 agent 名：

```python
# ottercode/team/mailbox.py:13-14
def _inbox(self, agent: str) -> Path:
    return self.dir / f"{agent}.jsonl"
```

**消息结构**：`send` 构造的字典，固定五个键加一个可选键（`mailbox.py:18-21`）：

```python
# ottercode/team/mailbox.py:18-21
msg = {"from": from_agent, "to": to_agent, "content": content,
       "type": msg_type, "ts": time.time()}
if metadata:
    msg["metadata"] = metadata
```

- `from` / `to`：发件人 / 收件人 agent 名。
- `content`：消息正文，字符串。
- `type`：消息类型，默认 `"message"`（`mailbox.py:17`）；协议层用它区分 `shutdown_request` / `shutdown_response` / `plan_approval_request` / `plan_approval_response` 等。
- `ts`：发送时刻的 `time.time()`，单调性不保证但够做时序参考。
- `metadata`（可选）：协议元数据字典，`protocols.py` 用它承载 `request_id`、`approve` 等，把单向消息缝成一次往返。

**三个方法签名**：

- `send(from_agent, to_agent, content, msg_type="message", metadata=None) -> None`（`mailbox.py:16-23`）
- `read_inbox(agent) -> list[dict]`（`mailbox.py:25-31`）
- `peek(agent) -> bool`（`mailbox.py:33-35`）

## 三、核心代码讲解

### send：追加一行 JSON

`send` 只做一件事——把消息序列化成一行 JSON 追加到**收件人**的文件末尾（`mailbox.py:22-23`）。注意它写的是 `self._inbox(to_agent)`，即写收件人的收件箱，不是发件人的，这是邮箱模型最基本的方向约定。

```python
# ottercode/team/mailbox.py:22-23
with self._inbox(to_agent).open("a", encoding="utf-8") as f:
    f.write(json.dumps(msg, ensure_ascii=False) + "\n")
```

`"a"` 模式是关键：文件不存在就创建、存在就追加，且 POSIX 下对同一文件的追加写对小数据块是原子的。`ensure_ascii=False` 保留中文，每条消息独占一行（`\n` 分隔），所以整个文件就是标准 JSONL。`metadata` 为空时干脆不写这个键（`mailbox.py:20-21`），保持消息体精简。

### read_inbox：读全部 → 解析 → 删文件（破坏性消费）

`read_inbox` 是这个模块语义最重的方法，它把“取信”实现成“一把取走所有信并销毁邮箱文件”（`mailbox.py:25-31`）：

```python
# ottercode/team/mailbox.py:25-31
def read_inbox(self, agent: str) -> list[dict]:
    inbox = self._inbox(agent)
    if not inbox.exists():
        return []
    lines = inbox.read_text(encoding="utf-8").splitlines()
    inbox.unlink()
    return [json.loads(l) for l in lines if l.strip()]
```

四步：文件不存在直接返回空列表（`mailbox.py:27-28`，避免对不存在的 agent 抛异常）；`read_text` 一次性读全文再 `splitlines()` 切成行（`mailbox.py:29`）；`unlink()` 删掉整个文件（`mailbox.py:30`）；逐行 `json.loads`，跳过空行（`mailbox.py:31`）。

破坏性的核心就在 `unlink()`：读完即删，意味着这一批消息**只能被消费一次**。下一次 `read_inbox` 会因为文件不存在而返回 `[]`，除非期间又有新的 `send` 重建了文件。这天然实现了“消息取走即从队列移除”的语义，不需要任何额外的 ACK / 偏移量机制。代价是一个微小的竞态窗口（见第五节）。

注意它返回的是**当时邮箱里的全部消息**，不挑类型、不挑发件人。怎么处理是调用方的事——`board.py` 的 `idle_poll` 就是拿到列表后逐条 `if msg.get("type") == "shutdown_request"` 来分流（`board.py:29`）。

### peek：非破坏性探查

`peek` 是唯一不动文件的方法，只回答“这个 agent 有没有未读消息”（`mailbox.py:33-35`）：

```python
# ottercode/team/mailbox.py:33-35
def peek(self, agent: str) -> bool:
    inbox = self._inbox(agent)
    return inbox.exists() and inbox.stat().st_size > 0
```

两个条件 AND：文件存在 **且** 大于 0 字节。这避免了“文件刚被 unlink 但还没重建”的中间态误判为有信，也避免了把空文件（理论上不会出现，但防御性写法）当成有信。`peek` 是为“轮询但不消费”的访问模式准备的探针——上层可以先 `peek` 看有没有必要做一次更重的 `read_inbox`。目前仓库内的实际消费者（`board.idle_poll`）走的是直接 `read_inbox` 后判列表非空（`board.py:26-27`）作为工作触发，`peek` 作为 API 预留给更轻量的轮询路径。

## 四、异步通信模型

把三个方法合起来看，MessageBus 的通信模型可以概括为三句话：**append-only 写、破坏性读、按收件人分片**。

**append-only 写带来的并发友好**。多个 sender 同时往**同一个**收件人的文件追加，依赖的是 OS 对 append 模式小写入的原子性；多个 sender 往**不同**收件人文件追加则完全互不干扰。整条路径没有任何 Python 层的锁，也没有共享内存结构——并发协调被下推到了文件系统。这对 OtterCode 的多进程 agent 场景是合适的：每个 teammate 是独立进程，进程间本来就不共享内存，文件反而是它们天然能看到的共同状态。

**破坏性读模拟消息消费**。`read_inbox` 一次性 drain 整个收件箱并删文件，等价于“批量取走并确认”。这和经典消息队列里 consumer pull + auto-ack 的语义一致：取走即从队列消失。因为没有“部分读取 + 偏移量”机制，调用方必须一次性处理完拿到的全部消息，否则没处理完的部分就丢了——`board.idle_poll` 拿到列表后会先扫 `shutdown_request`，命中就回 `shutdown_response` 并返回（`board.py:29-35`），没命中就把整批当“有工作”处理（`board.py:35`），不会把消息塞回去。

**按收件人分片消除全局锁**。每个 agent 一个独立文件，意味着路由不需要一张全局表、不需要一个全局锁。A 给 B 发信只动 `B.jsonl`，A 给 C 发信只动 `C.jsonl`，B 读自己的信只动 `B.jsonl`——唯一的潜在争用点就是“多个 sender 同时给同一个 B 发信”和“B 自己 read_inbox”这两类对 `B.jsonl` 的并发访问。前者靠 append 原子性兜住，后者就是第五节要讨论的竞态。

**peek 用于轮询检查**。在不希望消费的场景下（比如决定要不要唤醒一个 agent、要不要触发一次 drain），`peek` 给出一个无损的“是否有信”布尔值。它和 `read_inbox` 构成“看 vs 取”的成对原语，对应消息系统里的 peek-vs-consume。

整套模型是**拉模式**：发送方 push 到文件，接收方主动 pull（poll）。没有推送通知、没有回调，接收方要么定时轮询（`board.py` 的 `IDLE_POLL_INTERVAL=5` 秒，`board.py:6`），要么在自己的事件循环里择机 `read_inbox`。这和 Actor 模型的“每个 actor 有一个 mailbox、消息按名寻址、接收方自己处理”高度同构（详见第六节）。

## 五、关键设计决策

**1. JSONL append，而不是内存队列或数据库。** 选 append-only JSONL 文件，换来三个好处：实现极简（一个方法十几行）、跨进程天然可见（OtterCode 的 teammate 是独立进程，内存队列做不到跨进程）、崩溃后可检视（邮箱文件就是审计日志，`cat` 一下就能看到谁给谁发了什么）。代价是性能：每条消息一次 `open` + `write` + `close`，吞吐远不如内存队列。但团队通信是低频、高语义的，吞吐根本不是瓶颈，简单和可观测才是。

**2. 破坏性 read，而不是“标记已读”或偏移量。** `read_inbox` 用 `unlink` 实现消费语义，而不是给每条消息加 `read` 标志、维护消费偏移量。这是有意的简化：团队消息本来就要被一次性处理掉，没有“重放历史”的需求；引入偏移量就要引入持久化游标、就要处理游标损坏、就要在并发读时加锁——这一整套复杂度对一个内部通信层不值得。`unlink` 一刀切干净，文件不存在就是空收件箱，状态空间极小。

**3. 文件而非内存，换来跨进程 + 持久化。** 这是和 `asyncio.Queue` / 内存 channel 最本质的区别。OtterCode 的 agent 跑在独立进程里（CLI 起的子进程、后台任务等），它们之间没有共享的 Python 对象，唯一共同可见的就是工作目录下的文件。把邮箱放在 `workdir()/.mailboxes/`（`mailbox.py:10`）意味着任何拿到工作目录的进程都能收发，且进程崩了邮箱不丢——下次启动还能读到未处理的消息。这是用“慢一点”换“能跨进程 + 不会丢”。

**4. metadata 字段承载协议元数据。** 消息体本身只有 `from/to/content/type/ts`，所有协议相关的附加信息都塞进可选的 `metadata` 字典。这是关键的扩展点：`ProtocolManager` 用 `metadata.request_id` 把一次请求和它的响应缝起来（`protocols.py:30` 发 `request_id`，`protocols.py:54` 收 `request_id`，`protocols.py:56` 靠 `type.endswith("_response")` 判断这是不是个响应），用 `metadata.approve` 表达批准/驳回（`protocols.py:49`、`protocols.py:61`）。底座不需要知道这些字段，只负责原样搬运——这是“通信层 dumb、语义在上层”的典型体现，新增协议类型不用改 `MessageBus` 一个字。

**5. 已知局限：read 与 unlink 之间的竞态窗口。** `read_inbox` 把“读”和“删”拆成两步（`mailbox.py:29` read_text、`mailbox.py:30` unlink），中间没有锁。如果进程 A 正在 `read_inbox(agent_B)`，在它 `read_text` 之后、`unlink` 之前的那个时间窗里，进程 C 给 B `send` 了一条消息，这条消息会被追加到**即将被删掉的文件**上，随 `unlink` 一起丢失。这是当前实现最实在的正确性瑕疵。缓解方向有：给 `read_inbox` 加 per-agent 文件锁（`fcntl.flock`）把读+删做成临界区、或改成“先 rename 再读”让并发 send 写到新文件名、或在上层用单消费者约束（同一 agent 只有一个进程在 read）。目前仓库里每个 agent 由单一 `idle_poll` 循环消费，单消费者假设基本成立，所以这个窗口在实践中很少被踩到——但它确实存在，面试时是区分“读过代码”和“想过代码”的分水岭问题。

## 六、面试可能问到的问题

**Q1：为什么用文件而不是内存队列（asyncio.Queue 之类）？**

核心原因是**跨进程**。OtterCode 的 teammate 是独立进程，lead 也是独立进程，它们之间没有共享的 Python 解释器、没有共享内存对象，`asyncio.Queue` 这种进程内结构根本传不过去。文件是它们唯一共同可见的存储。附带的好处是**持久化和可观测**：进程崩了邮箱还在，重启后还能读到未处理消息；调试时 `cat .mailboxes/lead.jsonl` 就是现成的审计日志。代价是吞吐低（每条消息一次文件 IO），但团队通信是低频高语义场景，吞吐不是瓶颈。换句话说，选文件是用“慢”换“能跨进程 + 不丢 + 可看”，在这个场景里这笔交易很值。

**Q2：破坏性 read 的语义是什么？为什么这么设计？**

`read_inbox` 读完整个文件就 `unlink`，意味着这批消息**只能被消费一次**，取走即从“队列”消失，等价于消息队列里的 pull + auto-ack。这样设计是为了用最小状态空间实现消费语义：不需要给每条消息加 `read` 标志、不需要维护消费偏移量、不需要持久化游标。“文件不存在 = 空收件箱”这一个事实就刻画了全部状态。代价是调用方必须一次性处理完拿到的全部消息——`board.idle_poll` 就是拿到列表后整批处理（`board.py:26-35`），不会把没处理的消息塞回去。如果未来需要“部分消费 + 重放”，就得改成偏移量模型，但目前团队协议不需要。

**Q3：多个进程同时 send 给同一个 agent，并发安全吗？**

基本安全，但要注意边界。`send` 用 `open("a")` 追加（`mailbox.py:22`），POSIX 对 append 模式的写入有原子性保证——具体来说，`O_APPEND` 保证每次 `write` 都先定位到文件末尾再写，且对小于 `PIPE_BUF`（通常 4KB）的写入，数据不会和别的写入交错。OtterCode 的消息一行 JSON 通常远小于 4KB，所以并发 append 不会把两条消息写串行成半行。但如果哪天消息体大到超过 `PIPE_BUF`，或者换到不保证 append 原子性的平台，就可能出现行交错。真正不安全的不在 send，而在 read_inbox——见 Q4。

**Q4：read_inbox 里 read 和 unlink 之间有竞态吗？消息会丢吗？**

会，这是当前实现最实在的瑕疵。`read_inbox` 先 `read_text`（`mailbox.py:29`）后 `unlink`（`mailbox.py:30`），两步之间没有锁。设进程 A 在 `read_inbox(B)`：A 读到的是 t1 时刻文件的全部内容；如果 t1→t2（unlink 之前）这个窗口里有进程 C 给 B `send` 了一条新消息，这条消息被追加到旧文件上，随后被 A 的 `unlink` 一起删掉——丢失。注意：t2 之后到达的 send 是安全的，因为 `open("a")` 会重建文件。所以丢失窗口严格是 `[read_text, unlink]` 这段。缓解方案有三：per-agent `fcntl.flock` 把读+删包成临界区；先 `rename` 到临时文件再读，让并发 send 写到新创建的同名文件；或在上层约束“每个 agent 只有一个消费者进程”，从根上消除并发 read/send 对同一文件的争用。仓库里 `idle_poll` 是单消费者，所以实践中这个窗口很少被踩到。

**Q5：metadata 字段是干什么用的？为什么不直接展开到消息体？**

`metadata` 是承载**协议元数据**的可选字典，让通信底座保持 dumb。例子：`ProtocolManager.request_shutdown` 发消息时带 `metadata={"request_id": req_id}`（`protocols.py:30`），teammate 回 `shutdown_response` 时把同一个 `request_id` 带回来（`board.py:32`），lead 的 `route_response` 靠 `metadata.request_id` 在 `pending` 字典里找到原始请求、靠 `type.endswith("_response")` 判断这是响应（`protocols.py:53-56`），再把状态置为 approved/rejected（`protocols.py:61`）。如果把 `request_id` / `approve` 这些直接提到消息体顶层，底座就得认识这些字段、就得跟着协议演化——这就把通信层和协议层耦合死了。塞进 `metadata` 的好处是：`MessageBus` 永远只认 `from/to/content/type/ts`，新增任何协议字段都只是往 `metadata` 里加键，底座零改动。这是“底座 dumb、语义上层”的扩展点设计。

**Q6：为什么每个 agent 独立一个文件，而不是一个大文件 + 收件人字段？**

为了**消除路由时的全局争用**。如果所有消息塞一个文件，每次 send 都要写同一个文件、每次 read 都要扫全文挑自己的——所有 agent 在这一个文件上排队的瓶颈，还得加锁防交错。拆成每 agent 一个文件后：A→B 只动 `B.jsonl`，A→C 只动 `C.jsonl`，B 读自己的信只动 `B.jsonl`，不同收件人的通信路径完全正交，不需要任何全局锁。代价是“广播给 N 个 agent”要做 N 次 append（N 个文件各写一次），但团队通信里广播是少数，点对点是主流，这个取舍划算。顺带，每 agent 一个文件也让“看某个 agent 的收件箱”变成直接 `cat` 一个文件，可观测性更好。

**Q7：这套模型和 Actor 模型是什么关系？**

高度同构，但有意做了简化。Actor 模型的核心是：每个 actor 有一个 mailbox、消息按 actor 地址异步投递、actor 一次处理一条消息、处理中可以发新消息或创建新 actor。MessageBus 对应了前两条——agent 名就是 actor 地址、`.mailboxes/{agent}.jsonl` 就是 mailbox、`send` 是异步 tell。差异在接收侧：经典 actor 的 receive 是**阻塞式模式匹配**（等消息、按模式取一条），而这里是**拉模式批量 drain**——`read_inbox` 一次取走全部、调用方自己分流，没有内置的 receive 匹配原语。也没有“一次严格处理一条”的约束，上层可以批量处理。所以更准确的说法是：MessageBus 借用了 actor 的“按名寻址 + 异步邮箱”骨架，但把接收语义简化成了文件 drain，以适配 OtterCode 的“agent 是跑循环的进程、自己择机收信”的实际形态。

**Q8：消息会丢失吗？丢了怎么办？**

会丢，有三类情况需要分清。一是**正常消费**——`read_inbox` 取走即删，这是设计意图，不是 bug。二是**竞态丢失**——Q4 说的 `[read_text, unlink]` 窗口里到达的消息会被一起 unlink 掉，这是真 bug，靠 per-agent 锁或单消费者约束缓解。三是**写未完成就崩溃**——`send` 是 open→write→close，如果在 write 之后、close 之前进程崩了，文件里可能留下半行（没有结尾 `\n`），`read_inbox` 的 `json.loads` 会在那一行抛异常。注意 `read_inbox` 用列表推导逐行 parse（`mailbox.py:31`），一行坏了会让整个 `read_inbox` 抛异常、且因为异常发生在 `unlink` 之后，文件已经被删了——半行坏数据反而把整批消息都搭进去了。改进方向：把 `json.loads` 包 try/except 跳过坏行，或在 unlink 前做完整解析。`ts` 字段和上层 `request_id` 机制部分补偿了丢失影响——协议层靠 `pending` 字典追踪未决请求（`protocols.py:24`），响应没回来可以重发或超时处理，不至于因为单条消息丢了就卡死整个协议。
