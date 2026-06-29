# API 层 —— FastAPI + Web UI (Phase 2)

> 一句话定位：HTTP 层包住同一个 ottercode/ 核心，零核心改动。SSE 流式推送 agent 事件。

## 一、整体架构定位

OtterCode 的核心 agent 能力（`AgentLoop`、工具注册表、planning/memory/hooks 等机制）原本只通过 `ottercode/cli/app.py` 的交互式 REPL 暴露，只能本地 stdin/stdout 交互，无法被 Web 前端或远程客户端消费。Phase 2 的任务是不动核心、把这层能力包一层 HTTP 传输。

`ottercode/api/` 包就是这层传输层，三个文件各司其职：

- `events.py`：定义流式事件的最小数据结构（`Event` + 线程安全 `EventQueue`）。
- `sessions.py`：`SessionManager` 管理会话生命周期；`Session.send` 复用核心 `AgentLoop.run`，跑完循环后从消息历史派生出 `assistant` / `tool_results` / `done` 事件。
- `server.py`：`create_app` 工厂创建 FastAPI 实例，暴露端点，用 `StreamingResponse` 走 SSE 把事件推给前端，并把 `web/` 静态目录挂到 `/static`。

关键约束：**核心 `ottercode/` 一行不改**。`build_agent(cfg)`（`ottercode/cli/app.py:10`）是 CLI 和 HTTP 共用的同一个装配函数，HTTP 层只是拿到了它返回的 `(loop, state)`，没有为 Web 场景重新实现循环。这使得 Web 与 CLI 行为一致、机制（todo/memory/background 等）全部可用。

## 二、核心数据结构

### Event（`ottercode/api/events.py:6-9`）

```python
@dataclass
class Event:
    type: str       # "assistant" | "tool_results" | "done" | "error"
    data: dict = field(default_factory=dict)
```

一个事件就是 `(type, data)` 二元组。`type` 取四种值：

- `assistant`：模型一轮输出的文本与 tool_use 调用，`data` 形如 `{"text", "tool_calls", "stop_reason"}`。
- `tool_results`：该轮工具执行结果，`data` 形如 `{"results": [{"tool_use_id","content","is_error"}]}`。
- `done`：本次 `send` 正常结束，`data` 为空。
- `error`：循环抛异常，`data` 形如 `{"message": str}`，且之后**不再**发 `done`（见 `sessions.py:94-96`）。

### EventQueue（`ottercode/api/events.py:12-28`）

```python
class EventQueue:
    def __init__(self):
        self._q: "queue.Queue[Event]" = queue.Queue()
    def put(self, event: Event) -> None:
        self._q.put(event)
    def drain(self) -> list:
        out = []
        while True:
            try:
                out.append(self._q.get_nowait())
            except queue.Empty:
                break
        return out
```

`queue.Queue` 本身线程安全，所以 `put` / `drain` 是安全的。`drain` 一次性把队列里所有事件取空成 list 返回——这是“事件一次性 drain”语义的基础，决定了 `Session.send` 实际上是“跑完循环再一把倒出事件”，而非逐 token 实时流（见第四节）。

### Session（`ottercode/api/sessions.py:53-60`）

```python
@dataclass
class Session:
    id: str
    loop: object
    state: dict
    messages: list = field(default_factory=list)
    queue: EventQueue = field(default_factory=EventQueue)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
```

一个会话持有：会话 id、核心 `AgentLoop`、机制 state（todo/memory/background 等）、消息历史 `messages`、事件队列 `queue`，以及一个 `_lock`。`_lock` 是 commit `22a9cf3`（serialize per-session sends with a lock）引入的，保证同一会话的并发 `send` 串行化（见第五节）。

### SessionManager（`ottercode/api/sessions.py:101-123`）

```python
class SessionManager:
    def __init__(self, default_config: "Config | None" = None):
        self._sessions: dict[str, Session] = {}
        self._default_config = default_config
    def create(self, config=None) -> str: ...   # 建 agent + 独立 loop，返回 sid
    def get(self, session_id: str) -> Session: ...  # 缺失抛 KeyError
    def list(self) -> list: ...                 # 返回所有 sid
```

`create`（`sessions.py:106-115`）：`cfg = config or self._default_config or Config()` → `loop, state = build_agent(cfg)` → `sid = uuid.uuid4().hex[:12]`（12 位十六进制）→ 装进 `Session` 存入字典。**每个会话独立 `build_agent`，即独立的 `AgentLoop` 与 state**，会话间无共享状态。

## 三、核心代码讲解

### 3.1 events.py：Event / EventQueue

见第二节。`EventQueue` 只是 `queue.Queue` 的薄封装，`drain` 用 `get_nowait` + 捕获 `queue.Empty` 把队列清空。没有阻塞等待逻辑——因为事件的产生和消费都在 `Session.send` 同一次调用里完成。

### 3.2 sessions.py：Session.send 与事件派生

`Session.send`（`sessions.py:62-98`）是整个 HTTP 层最关键的方法。它的工作流：

1. **加锁并追加 user 轮**（`sessions.py:82-83`）：
   ```python
   with self._lock:
       self.messages.append({"role": "user", "content": user_text})
       start = len(self.messages)  # 本次 send 之前的历史长度
   ```
   `start` 记下“本次 send 之前消息列表的长度”，用于之后只派生**本次新增**的轮次。

2. **同步阻塞跑循环**（`sessions.py:86`）：
   ```python
   self.loop.run(self.messages)
   ```
   `AgentLoop.run`（`ottercode/core/loop.py:33-88`）会在 `self.messages` 上原地追加 assistant 轮与 tool_results 轮，直到 `stop_reason != "tool_use"` 或到达 `max_turns`。注意这一步**完全同步阻塞**，循环内部所有 turn 全部跑完才返回。

3. **从 `messages[start:]` 派生事件**（`sessions.py:87-93`）：
   ```python
   for msg in self.messages[start:]:
       if msg.get("role") == "assistant":
           self.queue.put(Event("assistant", _extract_assistant_from_msg(msg)))
       elif msg.get("role") == "user":
           results = _extract_tool_results_from_msg(msg)
           if results:
               self.queue.put(Event("tool_results", {"results": results}))
   ```
   按消息顺序遍历本次新增的消息：assistant 轮派生 `assistant` 事件，含 tool_result 块的 user 轮派生 `tool_results` 事件。顺序天然正确（assistant → tool_results → assistant → …）。

4. **异常分支**（`sessions.py:94-96`）：
   ```python
   except Exception as e:
       self.queue.put(Event("error", {"message": str(e)}))
       return self.queue.drain()
   ```
   循环抛异常时发一个 `error` 事件并**立即返回**，**不发 `done`**。这是 commit `cd2414c`（emit error event on loop failure）：因为 SSE 的 200 响应头此时已经发出，无法再改状态码，所以用一个干净的 `error` 事件结束，而不是让流被异常静默截断。

5. **正常结束**（`sessions.py:97-98`）：
   ```python
   self.queue.put(Event("done", {}))
   return self.queue.drain()
   ```
   发 `done`，然后 `drain` 把这一整批事件作为 list 返回。

两个派生辅助函数：

- `_extract_assistant_from_msg`（`sessions.py:10-31`）：把 assistant 消息的 content 块列表拆成 `{"text": 拼接文本, "tool_calls": [{id,name,input}], "stop_reason": "tool_use"|"end_turn"}`。文本块拼接、tool_use 块转 tool_calls。
- `_extract_tool_results_from_msg`（`sessions.py:34-50`）：从 user 消息里抽 `tool_result` 块成 `[{tool_use_id, content, is_error}]`；若该 user 消息没有 tool_result 块（比如纯字符串内容或 pre_turn hook 注入的 reminder）返回 `[]`，于是不会派生 `tool_results` 事件。

### 3.3 server.py：create_app 工厂 + 5 端点 + 静态挂载

`create_app(default_config=None)`（`server.py:15-65`）是一个**工厂函数**，每次调用都新建一个 `FastAPI` 和一个 `SessionManager`，后者活在闭包里（`server.py:21`），模块级没有句柄：

```python
def create_app(default_config=None) -> FastAPI:
    ...
    app = FastAPI(title="OtterCode API")
    manager = SessionManager(default_config)   # 闭包隔离
```

静态资源挂载（`server.py:23-29`）：定位 `web/` 目录，存在则 `app.mount("/static", ...)`，并注册根路由 `/` 返回 `index.html`。

五个 API 端点：

| 端点 | 方法 | 代码 | 行为 |
|---|---|---|---|
| `/sessions` | POST | `server.py:31-34` | `manager.create()` 新建会话，返回 `{"session_id": sid}` |
| `/sessions` | GET | `server.py:36-38` | `manager.list()` 返回所有 sid |
| `/sessions/{sid}/messages` | POST | `server.py:40-53` | SSE 流：发消息、流式推事件 |
| `/tasks` | GET | `server.py:55-59` | `list_tasks()` 返回任务列表 |
| `/tasks/unclaimed` | GET | `server.py:61-63` | `scan_unclaimed_tasks()` 返回未认领任务 |

SSE 端点（`server.py:40-53`）是核心：

```python
@app.post("/sessions/{sid}/messages")
def send_message(sid: str, msg: MessageIn):
    try:
        session = manager.get(sid)
    except KeyError:
        raise HTTPException(status_code=404, detail="session not found")  # 流开始前 404

    def event_stream():
        for event in session.send(msg.content):
            payload = json.dumps({"type": event.type, "data": event.data},
                                 ensure_ascii=False)
            yield f"data: {payload}\n\n"
    return StreamingResponse(event_stream(), media_type="text/event-stream")
```

404 检查（`server.py:42-45`）**在 `StreamingResponse` 构造之前**：缺会话直接抛 `HTTPException(404)`，返回标准 404，绝不进入流。

模块级 `app = create_app()`（`server.py:71`）给 `uvicorn ottercode.api.server:app` 用；`main()`（`server.py:74-88`）则从 `.env` 加载配置、设 workdir、`load_config()` 后建一个带配置的全新 app 跑 uvicorn。注释（`server.py:68-70`）明确：SessionManager 只活在闭包里，模块级没有它的句柄。

## 四、SSE 流式与事件派生

### 4.1 这不是真并发流式

`AgentLoop.run` 是**同步阻塞**的（`loop.py:33-88`），`Session.send` 第 2 步等它跑完所有 turn 才进入第 3 步派生事件。所以从客户端视角看，事件是“循环全部结束后一次性 drain 出来”的——并非逐 token / 逐 turn 实时推送。这是 Phase 2 的已知限制：要真·token 流，核心 loop 得改成生成器或异步，但那会破坏“零核心改动”的约束。

注释（`sessions.py:66-68`）明确承认这点：“This yields correct interleaving ... and is equivalent to streaming given events already drain all-at-once.”——因为 `drain` 本来就是一次倒空，顺序正确就够，实时性在这个阶段不是目标。

### 4.2 SSE 事件格式

`event_stream`（`server.py:47-51`）把每个 `Event` 序列化成 SSE 的 `data:` 行：

```
data: {"type": "assistant", "data": {"text": "...", "tool_calls": [...], "stop_reason": "tool_use"}}\n\n
data: {"type": "tool_results", "data": {"results": [...]}}\n\n
data: {"type": "done", "data": {}}\n\n
```

`json.dumps(..., ensure_ascii=False)` 保证中文不转义。`media_type="text/event-stream"` 让浏览器 `EventSource` 能直接消费。

### 4.3 为什么从消息历史派生而非 post_turn hook

这是 Phase 2 审查发现的 **Critical bug** 及其修复要点。表面看，最“优雅”的流式方案是给 `AgentLoop` 加个回调，每个 turn 结束时把事件推给客户端——但 `post_turn` hook 做不到，原因是 `AgentLoop.run` 的调用时序（`loop.py`）：

1. `loop.py:54`：`messages.append({"role": "assistant", "content": content})` —— 追加 assistant 轮。
2. `loop.py:56-60`：`self.post_turn(response, messages)` —— **立即**调用 post_turn。
3. `loop.py:62-63`：若 `stop_reason != "tool_use"`，`return`。
4. `loop.py:65-87`：dispatch 工具，`loop.py:87` `messages.append({"role": "user", "content": results})` —— 追加 tool_results 轮。

`post_turn` 在第 2 步执行，而 tool_results 轮要到第 4 步才被追加。**所以 post_turn hook 看到的 `messages` 里根本没有 tool_results 轮**——它永远观察不到工具结果。如果用 post_turn 派生 `tool_results` 事件，就会丢掉所有工具结果事件。

修复方式就是 `Session.send` 的“从 `messages[start:]` 派生”：循环跑完后，消息历史里 assistant 轮和 tool_results 轮都已齐全，按顺序遍历即可正确派生两类事件。代价是失去实时性，但换来正确且零核心改动（`sessions.py:69-73` 的注释完整记录了这个推理）。

注意 `SessionManager.create`（`sessions.py:111-113`）特意**保留**了 `build_agent` 装配的 post_turn（它带 background-runner hook，必须继续跑），流式事件改由 `Session.send` 从历史派生，两条路径互不干扰。

## 五、关键设计决策

1. **`create_app` 工厂（测试隔离）**：`server.py:15` 每次调用新建独立 `SessionManager`，活在闭包里。测试可以 `create_app()` 拿到干净实例，互不污染；模块级 `app`（`server.py:71`）仅供 uvicorn 直接启动。

2. **每会话独立 loop（无共享状态）**：`SessionManager.create`（`sessions.py:106-115`）每次都 `build_agent(cfg)`，每个会话有自己的 `AgentLoop`、自己的 `state`（todo/memory/background…）。会话之间天然隔离，不需要锁跨会话状态。

3. **SSE 而非 WebSocket**：agent 事件是单向 server→client 推送（assistant 文本、工具结果、done），客户端只需一次 POST 发消息。SSE 走标准 HTTP、`EventSource` 自动重连、穿代理友好，单向场景下比 WebSocket 轻得多。

4. **从消息历史派生事件（避免改循环）**：如第四节所述，`post_turn` 时序看不到 tool_results，而改循环会破坏“零核心改动”。从 `messages[start:]` 派生是唯一既正确又不碰核心的方案。

5. **404 在流开始前**：`server.py:42-45` 在构造 `StreamingResponse` 之前 `get(sid)`，缺会话抛 `HTTPException(404)`。一旦流开始，状态码已是 200，再想报 404 就不可能了——所以必须前置。这让“缺会话”是一个干净的标准 HTTP 404，而不是一个污染了 `text/event-stream` 的错误流。

6. **错误事件而非截断流**：`sessions.py:94-96` 循环异常时发 `error` 事件并提前返回（无 `done`）。200 已发出无法改码，用结构化 error 事件让客户端能明确感知失败，而非收到半截流后超时。

7. **每会话 `_lock` 串行化**：`sessions.py:60,82`，commit `22a9cf3`。同一会话并发 `send` 会被锁串行，避免 `messages` 历史交错、`start` 偏移错乱。`drain` 在锁内一次倒空，事件不会跨 send 交错。

8. **静态文件挂载 `/static`**：`server.py:23-29`，`web/`（`index.html`/`app.js`/`style.css`）挂到 `/static`，根 `/` 返回 `index.html`，前后端同源部署。

**已知限制**：loop 同步阻塞 → 事件非实时 token 流，客户端要等循环跑完才收到第一批事件。要真实时流需核心改异步/生成器（Phase 3+ 范畴）。

## 六、面试可能问到的问题

**Q1：为什么核心零改动就能加 HTTP 层？核心 loop 没有为 Web 场景做任何适配吗？**

A：因为核心 `AgentLoop` 的扩展点设计得足够通用。`build_agent(cfg)`（`ottercode/cli/app.py:10`）是 CLI 和 HTTP 共用的装配函数，返回 `(loop, state)`。`AgentLoop.run(messages)`（`loop.py:33`）接受一个 list 原地追加消息，既不依赖 stdin/stdout，也不依赖调用方是 REPL 还是 HTTP handler。HTTP 层只需拿到 `(loop, state)`、维护 `messages`、在 `run` 之后从历史派生事件即可。机制（todo/memory/background/hooks）全部通过 `pre_turn`/`post_turn`/`pre_tool_use` 等 hook 挂载，与传输层正交。所以“零改动”成立的根因是核心已经面向“消息 list + hook”抽象，传输层只是另一个调用方。

**Q2：SSE 和 WebSocket 这里怎么选？为什么不用 WebSocket？**

A：OtterCode 的交互模型是“客户端发一条消息、服务端推一轮 agent 事件流”，是严格的单向 server→client 推送。SSE 走普通 HTTP POST + `text/event-stream` 响应，`EventSource` 自动重连、穿 Nginx/代理无障碍、无需升级握手。WebSocket 的双向通道在这里用不上（客户端发消息用普通 POST 就够），却带来握手、心跳、状态码语义复杂等额外成本。单向推送场景 SSE 是更小代价的正确选择。

**Q3：loop 是同步阻塞的，怎么实现“流式”？这个权衡的代价是什么？**

A：严格说 Phase 2 不是真流式。`Session.send`（`sessions.py:86`）先同步等 `loop.run` 跑完所有 turn，再从 `messages[start:]` 一次性派生全部事件，`queue.drain()` 一次倒空。`StreamingResponse` 的 `event_stream` 生成器虽然 `yield` 一条条发，但事件产生本身是循环结束后批量完成的——客户端体感是“等一段后批量到达”。代价：失去逐 token 实时性，长任务首字节延迟高。收益：正确的事件交错（assistant → tool_results → …）、零核心改动、实现极简。要真实时流，核心 loop 得改成生成器 `yield` 每个 turn，但那会破坏 `run` 的同步契约，属于 Phase 3+ 范畴。

**Q4：为什么从 messages 派生事件，而不是用 post_turn hook 实时推？**

A：这是审查发现的 Critical bug。`AgentLoop.run` 的时序（`loop.py:54-87`）：先 `messages.append(assistant)`（`loop.py:54`），**紧接着**调用 `post_turn`（`loop.py:56-60`），然后才 dispatch 工具并在 `loop.py:87` `messages.append(tool_results user 轮)`。所以 post_turn 执行时，`messages` 里只有 assistant 轮，**tool_results 轮还没被追加**——post_turn 永远看不到工具结果。若用 post_turn 派生 `tool_results` 事件，所有工具结果都会丢失。从 `messages[start:]` 派生（`sessions.py:87-93`）则在循环跑完后历史齐全时遍历，assistant 轮和 tool_results 轮都在，顺序天然正确。代价是牺牲实时性，但这是不碰核心的唯一正确解。

**Q5：多个会话之间如何隔离？并发安全吗？**

A：两层隔离。会话间：`SessionManager.create`（`sessions.py:106-115`）每个会话独立 `build_agent(cfg)`，各自有独立 `AgentLoop`、独立 `state`、独立 `messages`、独立 `queue`，会话之间无共享可变状态，天然隔离。会话内：`Session._lock`（`sessions.py:60`）在 `send` 入口加锁（`sessions.py:82`），同一会话的并发 `send` 串行化——否则两个 send 交错追加 `messages`、`start` 偏移会错乱、`drain` 会跨 send 串事件。锁内 `drain` 一次倒空，保证事件批次不交错。不同会话的 send 不竞争同一把锁，可真并发。

**Q6：SSE 事件的具体格式是什么？前端怎么消费？**

A：每条事件是 `data: {json}\n\n`（`server.py:49-51`），json 为 `{"type": "assistant"|"tool_results"|"done"|"error", "data": {...}}`，`ensure_ascii=False` 保中文。`assistant` 的 data 是 `{"text", "tool_calls":[{id,name,input}], "stop_reason"}`；`tool_results` 是 `{"results":[{tool_use_id,content,is_error}]}`；`done` 是 `{}`；`error` 是 `{"message": str}` 且之后无 `done`。前端用 `EventSource` 或 `fetch` + `ReadableStream` 解析 `text/event-stream`，按 `type` 分发渲染。`stop_reason` 让前端知道这轮要不要等 tool_results。

**Q7：缺会话时为什么必须在流开始前返回 404？放进 event_stream 里报错不行吗？**

A：SSE 一旦开始，`StreamingResponse` 已经把 200 + `text/event-stream` 头发出去了，HTTP 状态码无法再改。如果把 `get(sid)` 放进 `event_stream` 生成器内部，缺会话时会以 200 开流，要么得在流里塞一个 error 事件（语义不对——这是“会话不存在”的 4xx，不是“循环出错”的 error 事件），要么流直接空掉让客户端超时。`server.py:42-45` 把检查前置到 `StreamingResponse` 构造之前，缺会话就是干净的标准 HTTP 404，不污染流、不与 `error` 事件语义混淆。这体现了“流外错误用 HTTP 状态码、流内错误用 error 事件”的清晰分层。

**Q8：怎么测这个 FastAPI 应用？如何 mock 掉真实的 LLM 调用？**

A：用 `httpx` 的 ASGI transport 直接驱动 `create_app()` 产出的 app，无需起真实 uvicorn。典型做法：`client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()))`，然后 `POST /sessions` 拿 sid、`POST /sessions/{sid}/messages` 读 SSE 流。要 mock LLM，因为 `build_agent` 通过模块对象解析 `llm_registry.make_client`（`ottercode/cli/app.py:15` 的注释专门说明这点——避免 `from ... import make_client` 把名字绑死、绕过 monkeypatch），所以测试 monkeypatch `ottercode.llm.registry.make_client` 返回一个假 client，其 `create(msgs, system, specs)` 返回带 `content`/`stop_reason`/`tool_calls` 的假 response 对象即可。`create_app` 工厂保证每个测试拿到独立 `SessionManager`，无跨测试污染。SSE 响应可直接 `client.stream` 读 `data:` 行解析断言事件序列。
