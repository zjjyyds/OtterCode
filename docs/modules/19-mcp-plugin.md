# 19 · MCP Plugin —— 外部工具接入

> 一句话定位：能力不够？插上 MCP。把外部 MCP 服务器的工具接进同一个工具池。

## 一、整体架构定位

MCP Plugin 解决的核心问题是"agent 工具能力固定、无法接外部服务"。

一个 coding agent 内置的工具集合（读文件、跑命令、搜代码……）在出厂时就被写死，但真实场景里用户往往希望接入自己的外部能力：查文档、调内部 API、操作数据库、连企业知识库。每接一个新能力就改 agent 源码、加一个 builtin 工具显然不现实——既不可扩展，也轮不到 agent 作者去实现每个第三方集成。

[MCP（Model Context Protocol）](https://modelcontextprotocol.io) 的思路是把"工具提供方"和"工具消费方"解耦：外部服务以 MCP server 的形式暴露一组工具（带 name、description、inputSchema 和一个可调用的 handler），agent 作为 MCP client 去发现并调用这些工具。这样 agent 不用知道每个第三方集成的细节，只要能连 MCP server、把它的工具拉进自己的工具池即可。

OtterCode 的做法是在内置工具池之上加一层 MCP 接入：

- 外部 MCP server 的工具被注册进**同一个 Registry**，和内置工具同池调度、统一 dispatch。
- 用 `mcp__{server}__{tool}` 三段式前缀给 MCP 工具命名，避免和内置工具重名。
- 用 `connect_mcp` 这个"元工具"让 agent 自己在运行时按 server 名连接 MCP server，连接后立刻把新工具装配进活动 Registry，无需重启。

当前实现用 mock server 演示机制（`MOCK_SERVERS`），不引入真实 MCP transport/OAuth，但命名、装配、按值捕获闭包、统一调度这条主链路是完整的，替换成真实 transport 即可对接生产 MCP server。

## 二、核心数据结构

### 2.1 normalize_mcp_name —— 名字清洗

MCP 工具名最终要拼进 `mcp__{server}__{tool}` 作为 Registry 的 key。Registry 的 key 本身是任意字符串，但工具名里如果带 `.`、`/`、空格等字符，既不利于日志可读，也可能在某些下游（如 LLM tool-use schema 校验、命令行展示）里出问题。所以先用正则把非法字符统一替换成 `_`（`ottercode/mcp.py:5-9`）：

```python
# ottercode/mcp.py:5
_INVALID = re.compile(r'[^a-zA-Z0-9_-]')

def normalize_mcp_name(name: str) -> str:
    return _INVALID.sub('_', name)
```

`[^a-zA-Z0-9_-]` 匹配"非字母数字下划线短横线"的任意字符，全部替换为 `_`。例如 `docs.search` → `docs_search`（见 `tests/test_mcp.py:8`），`ok-name_1` 保持不变（`tests/test_mcp.py:9`）。

### 2.2 MCPClient —— 单个 MCP server 的客户端

每个连进来的 MCP server 对应一个 `MCPClient`，持有它的名字、工具定义列表和 handler 映射（`ottercode/mcp.py:12-16`）：

```python
# ottercode/mcp.py:12-16
class MCPClient:
    def __init__(self, name: str):
        self.name = name
        self.tools: list[dict] = []
        self._handlers: dict[str, callable] = {}
```

- `tools`：工具定义列表，每个元素是 `{"name", "description", "inputSchema", ...}` 这样的 dict（结构对齐 MCP 协议的 tool definition）。
- `_handlers`：`tool_name → callable` 的映射，是真正干活的函数。把"定义"和"实现"分开存，是因为定义要被装配进 Registry 给 LLM 看，而实现只在 dispatch 时按 name 取。

### 2.3 MCPRegistry —— MCP server 注册表

`MCPRegistry` 管理所有已连接的 MCPClient（`ottercode/mcp.py:45-47`）：

```python
# ottercode/mcp.py:45-47
class MCPRegistry:
    def __init__(self):
        self.clients: dict[str, MCPClient] = {}
```

`clients` 是 `server_name → MCPClient` 的 dict。`MCPRegistry` 自己不存"装配后的工具"——装配结果直接写进全局 `Registry`，`MCPRegistry` 只负责"持有 client + 触发装配"。

### 2.4 MOCK_SERVERS —— 测试用 mock server

为了让机制可演示、可测试，又不引入真实 MCP 运行时，模块内置了一个 mock server 表（`ottercode/mcp.py:34-42`）：

```python
# ottercode/mcp.py:33-42
# Mock MCP servers for testing (no real transport).
MOCK_SERVERS: dict[str, tuple[list[dict], dict]] = {
    "docs": (
        [{"name": "search", "description": "Search documentation. (readOnly)",
          "inputSchema": {"type": "object",
                          "properties": {"query": {"type": "string"}},
                          "required": ["query"]}}],
        {"search": lambda query: f"docs results for {query}"},
    ),
}
```

每个 entry 是 `(tool_defs, handlers)` 二元组：`tool_defs` 是工具定义列表（含 `inputSchema`），`handlers` 是 `name → callable`。`docs` server 提供一个 `search` 工具，handler 是个返回字符串的 lambda。真实 MCP 接入时，这个表会被"连接到真实 server、拉取 tool list、拿到 callable"的过程替代，但产出物结构一致。

## 三、核心代码讲解

### 3.1 MCPClient.register / call_tool

`register` 把工具定义和 handler 分别追加/合并进 client（`ottercode/mcp.py:18-21`）：

```python
# ottercode/mcp.py:18-21
def register(self, tool_defs: list[dict], handlers: dict) -> None:
    for td in tool_defs:
        self.tools.append(td)
    self._handlers.update(handlers)
```

`call_tool` 是真正执行一个 MCP 工具的入口，**返回 str**（注意：不是 `ToolResult`），找不到 handler 或抛异常都返回字符串（`ottercode/mcp.py:23-30`）：

```python
# ottercode/mcp.py:23-30
def call_tool(self, tool_name: str, args: dict) -> str:
    h = self._handlers.get(tool_name)
    if not h:
        return f"Unknown MCP tool: {tool_name}"
    try:
        return str(h(**args))
    except Exception as e:
        return f"Error: {e}"
```

返回 `str` 是有意为之：`call_tool` 是 MCPClient 的内部执行原语，"是否包成 ToolResult"由上层（装配时的闭包）决定，这样 MCPClient 本身不依赖 `ToolResult` 的语义，更内聚。异常被吞成 `"Error: ..."` 字符串，保证一个工具出错不会让整个 agent loop 崩溃。

### 3.2 MCPRegistry.connect —— 连接一个 server

`connect` 创建一个 `MCPClient`，注册工具，存进 `clients`，返回一段人类可读的连接信息（`ottercode/mcp.py:49-53`）：

```python
# ottercode/mcp.py:49-53
def connect(self, name: str, tool_defs: list[dict], handlers: dict) -> str:
    client = MCPClient(name)
    client.register(tool_defs, handlers)
    self.clients[name] = client
    return f"Connected MCP server {name} ({len(tool_defs)} tools)"
```

注意 `connect` 只"登记"client，**不**触碰全局 Registry。把 client 加进 `clients` 和把它的工具装配进 Registry 是分离的两步——前者是状态持有，后者由 `assemble_into` 单独负责。这个分离让"连接"和"装配"可以独立触发，也支撑 `connect_mcp` 的"连完即装配"组合。

### 3.3 MCPRegistry.assemble_into —— 把 MCP 工具装配进 Registry

这是整个模块的核心。遍历所有 client，把每个工具转成一个带 `mcp__` 前缀的 `ToolSpec`，注册进传入的 `registry`，返回装配的工具数（`ottercode/mcp.py:55-69`）：

```python
# ottercode/mcp.py:55-69
def assemble_into(self, registry) -> int:
    count = 0
    for server_name, client in self.clients.items():
        safe_server = normalize_mcp_name(server_name)
        for td in client.tools:
            safe_tool = normalize_mcp_name(td["name"])
            prefixed = f"mcp__{safe_server}__{safe_tool}"
            registry.register(ToolSpec(
                prefixed,
                td.get("description", ""),
                td.get("inputSchema", {"type": "object"}),
                (lambda *, c=client, t=td["name"], **kw:
                    ToolResult(c.call_tool(t, kw)))))
            count += 1
    return count
```

逐行拆解：

- **双层循环**：外层遍历 `clients`（每个 server），内层遍历 `client.tools`（每个工具）。`count` 累计装配总数。
- **名字清洗 + 前缀**（`mcp.py:58-61`）：`safe_server`、`safe_tool` 都过 `normalize_mcp_name`，再拼成 `mcp__{safe_server}__{safe_tool}`。双下划线分段既防冲突又便于解析时按 `mcp__` 前缀识别 MCP 工具。
- **inputSchema → input_schema 映射**（`mcp.py:65`）：MCP 协议用 camelCase 的 `inputSchema`，而 `ToolSpec` 用 snake_case 的 `input_schema`（见 `ottercode/core/tools.py:17`）。这里 `td.get("inputSchema", {"type": "object"})` 做了字段名转换，缺省回落到一个空 object schema。
- **handler 闭包按值捕获**（`mcp.py:66-67`）：这是最关键的一行，详见下一节。

`assemble_into` 是**幂等的**：重复调用时，`registry.register` 对同名 key 是覆盖写（`ottercode/core/tools.py:25-26` 的 `self._specs[spec.name] = spec`），所以重新装配只是用最新 spec 覆盖旧 spec，不会重复堆积。

### 3.4 mcp_connect_spec —— connect_mcp 元工具

`mcp_connect_spec` 把"连接 MCP server 并装配工具"包成一个 agent 可调用的工具（`ottercode/mcp.py:72-86`）：

```python
# ottercode/mcp.py:72-86
def mcp_connect_spec(mcp_registry: MCPRegistry, registry) -> ToolSpec:
    def connect_mcp(server: str) -> str:
        if server not in MOCK_SERVERS:
            return f"Unknown MCP server: {server}"
        tool_defs, handlers = MOCK_SERVERS[server]
        msg = mcp_registry.connect(server, tool_defs, handlers)
        # Re-assemble connected MCP tools into the live registry so they become
        # immediately callable by the agent loop (idempotent: re-registering a
        # prefixed name just overwrites the prior spec).
        mcp_registry.assemble_into(registry)
        return msg
    return ToolSpec("connect_mcp", "Connect to an MCP server and load its tools.",
                    {"type": "object", "properties": {"server": {"type": "string"}},
                     "required": ["server"]},
                    connect_mcp)
```

关键点：

- **handler 是 `connect_mcp`，返回 str**（`mcp.py:73-82`）：注意它返回的是 `msg`（一段字符串），不是 `ToolResult`。这是因为测试直接调 `spec.handler(server="docs")` 拿原始返回值（`tests/test_mcp.py:42`），不经过 `Registry.dispatch` 的 ToolResult 包装。生产路径上，`Registry.dispatch` 会对 str 返回值自动包成 `ToolResult`（`ottercode/core/tools.py:39-41` 的 `isinstance(out, ToolResult)` 判断 + `ToolResult(str(out))` 兜底），所以两种调用方式都兼容。
- **连完即装配**（`mcp.py:77,81`）：先 `connect` 登记 client，再立刻 `assemble_into(registry)` 把新工具塞进活动 Registry。注释明确指出这是幂等的——重新注册同名前缀工具只是覆盖。
- **闭包捕获两个 registry**（`mcp.py:72`）：`connect_mcp` 闭包同时捕获了 `mcp_registry`（MCP 注册表）和 `registry`（全局工具池），前者用于登记 client，后者用于装配目标。
- **server 白名单**（`mcp.py:74-75`）：只认 `MOCK_SERVERS` 里的 server，未知 server 返回提示字符串，不抛异常。

### 3.5 在 CLI 里的接线

`build_agent` 在 `config.enable_mcp` 为真时把整个 MCP 子系统挂上（`ottercode/cli/app.py:97-101`）：

```python
# ottercode/cli/app.py:97-101
if config.enable_mcp:
    from ottercode.mcp import MCPRegistry, mcp_connect_spec
    mcp_reg = MCPRegistry()
    state["mcp"] = mcp_reg
    registry.register(mcp_connect_spec(mcp_reg, registry))
```

- 创建 `MCPRegistry` 实例，存进 `state["mcp"]`（供外部观察/测试）。
- 调 `mcp_connect_spec(mcp_reg, registry)` 拿到 `connect_mcp` 这个 ToolSpec，注册进全局 `registry`。

注意：**启动时只注册了 `connect_mcp` 一个工具**，MCP server 的具体工具（如 `mcp__docs__search`）此时还不在 Registry 里——要等 agent 在对话中调 `connect_mcp(server="docs")` 才会被装配进来。这是"按需连接"的设计：不预先连任何 server，把"连哪个 server"的决策权交给模型。

装配后，`mcp__docs__search` 就和内置工具一样出现在 `registry.specs()`（用于生成给 LLM 的工具列表），dispatch 也走同一条路径（`tests/test_mcp.py:62-63` 端到端验证了 `reg.dispatch("mcp__docs__search", {"query": "python"})` 返回 mock 结果）。

## 四、工具池统一与按值捕获

### 4.1 MCP 工具和内置工具同池调度

装配后，MCP 工具和内置工具在**同一个 `Registry`** 里，对 agent loop 完全透明。`Registry.dispatch`（`ottercode/core/tools.py:33-43`）只认 tool name：

```python
# ottercode/core/tools.py:33-43
def dispatch(self, name: str, input: dict) -> ToolResult:
    spec = self._specs.get(name)
    if spec is None:
        return ToolResult(f"Unknown tool: {name}", is_error=True)
    try:
        out = spec.handler(**input)
        if isinstance(out, ToolResult):
            return out
        return ToolResult(str(out))
    except Exception as e:
        return ToolResult(f"Error: {e}", is_error=True)
```

dispatch 不区分工具来自 builtin 还是 MCP——它只按 name 取 spec、调 handler、把返回值统一成 `ToolResult`。MCP 工具的 handler 闭包返回 `ToolResult`（`mcp.py:67`），`connect_mcp` 的 handler 返回 str（`mcp.py:82`），两者都被 `isinstance(out, ToolResult)` 这一行正确处理。这种"统一工具池 + 统一 dispatch"是 OtterCode 接入外部能力的核心抽象：任何新工具源只要能产出 `ToolSpec` 并 register 进 Registry，就自动获得和内置工具一样的调度待遇。

### 4.2 mcp__ 前缀防命名冲突

内置工具名（如 `read_file`、`run_command`、`todo_write`）是扁平的，MCP 工具如果直接用原名注册，极易撞名——两个 server 都叫 `search` 怎么办？`mcp__{server}__{tool}` 三段式前缀把命名空间显式编码进名字里：

- `mcp__` 前缀让任何下游（日志、权限检查、hook）一眼识别"这是 MCP 工具"。
- `{server}` 段隔离不同 server 的同名工具：`mcp__docs__search` 和 `mcp__web__search` 互不冲突。
- 双下划线 `__` 作分隔符，因为 `normalize_mcp_name` 已保证 server/tool 名里不含连续下划线会被误解析（非法字符已被替换成单个 `_`，但合法名本身也可能含 `_`，所以分隔符用双下划线降低歧义）。

### 4.3 handler 闭包的按值捕获（经典 Python 闭包陷阱）

`assemble_into` 里这行是全模块最精巧的一处（`ottercode/mcp.py:66-67`）：

```python
# ottercode/mcp.py:66-67
(lambda *, c=client, t=td["name"], **kw:
    ToolResult(c.call_tool(t, kw)))
```

为什么不用更直观的 `lambda **kw: client.call_tool(td["name"], kw)`？因为这是**经典的 Python 闭包晚绑定（late binding）陷阱**。

Python 的闭包捕获的是**变量本身**（按引用），不是定义时的值。在 `for` 循环里定义闭包，所有闭包共享同一个循环变量 `client`、`td`。等循环结束、这些 lambda 真正被调用时，`client` 和 `td` 已经停在**最后一次迭代**的值上——于是所有 MCP 工具的 handler 都会去调最后一个 client 的最后一个工具，结果全错。

用默认参数 `c=client, t=td["name"]` 是标准解法：默认参数的值在**函数定义时**求值并绑定，每次循环迭代都创建一个新的 lambda，把当时的 `client` 和 `td["name"]` 快照进默认参数。调用时 `c`、`t` 就是各自工具的 client 和 tool name，互不干扰。

两个默认参数缺一不可：

- `c=client`：`client` 是外层循环变量，不捕获则所有 handler 都指向最后一个 server 的 client。
- `t=td["name"]`：`td` 是内层循环变量，不捕获则所有 handler 都指向最后一个 tool 的 name（即便 client 对了，工具名也全错）。

`*,` 强制 `c`、`t` 只能以关键字传入（其实这里只是占位，真正传参的是 `**kw`），但更重要的是把 `c`、`t` 钉死为默认值。`**kw` 则接收 dispatch 传来的工具参数，原样透传给 `call_tool`。`tests/test_mcp.py:34` 的 `reg.dispatch("mcp__docs__search", {"query": "x"})` 返回 `r:x` 而不是别的工具结果，正是因为按值捕获保证了 handler 路由正确。

### 4.4 connect_mcp 触发重新装配

`connect_mcp` 的 handler 在 `connect` 之后立刻调 `assemble_into(registry)`（`mcp.py:81`）。这一步把"新连上的 server 的工具"同步进活动 Registry，使 agent 在**同一个对话轮次**内就能调用刚连上的工具，无需重启或重建 loop。

由于 `assemble_into` 是幂等的（覆盖写），重复调 `connect_mcp(server="docs")` 不会让 `mcp__docs__search` 重复注册——它只是被同名覆盖一次。这保证了"连接即装配"可以安全地重复触发。

## 五、关键设计决策

1. **`mcp__` 前缀防冲突 + 命名空间编码**。三段式 `mcp__{server}__{tool}` 把 server 名编进工具名，既避免和内置工具重名，也避免不同 server 间同名工具冲突，还便于下游按前缀识别 MCP 工具（`mcp.py:61`）。

2. **normalize 清洗非法字符**。`[^a-zA-Z0-9_-]` → `_`（`mcp.py:5-9`）保证拼接出的工具名只含安全字符，避免 `.`、`/`、空格等在日志、schema、命令行展示里出问题。注意清洗的是 server 名和 tool 名两段，前缀 `mcp__` 和分隔符 `__` 本身不受影响。

3. **inputSchema → input_schema 映射**。MCP 协议用 camelCase `inputSchema`，`ToolSpec` 用 snake_case `input_schema`（`tools.py:17`）。`td.get("inputSchema", {"type": "object"})`（`mcp.py:65`）做字段名转换并给缺省回落，让 MCP tool definition 直接复用内置工具的 schema 通道。

4. **按值捕获闭包**。`lambda *, c=client, t=td["name"], **kw:`（`mcp.py:66-67`）用默认参数把循环变量按值快照，规避 Python 闭包晚绑定陷阱。这是循环里造闭包的标配写法，两个默认参数分别钉死 client 和 tool name。

5. **mock server 测试，不引入真实 MCP 运行时/OAuth**。`MOCK_SERVERS`（`mcp.py:34-42`）用一个本地 dict 模拟"连 server 拉工具"的产出物，让命名、装配、dispatch、按值捕获这条主链路可端到端测试（`tests/test_mcp.py`），又不必拉起真实 MCP transport 或处理 OAuth。机制和真实接入解耦，替换数据源即可对接生产。

6. **connect_mcp 返回 str（非 ToolResult）**。`connect_mcp` 的 handler 返回 `msg` 字符串（`mcp.py:82`），因为测试直接调 `spec.handler(server=...)` 拿原始返回（`tests/test_mcp.py:42`）。生产路径上 `Registry.dispatch` 会把 str 自动包成 `ToolResult`（`tools.py:39-41`），两种调用方式都兼容。MCP 工具的 handler 闭包则返回 `ToolResult`（`mcp.py:67`），因为那才是 dispatch 期望的"工具执行结果"。

7. **连接与装配分离，连完即装配**。`connect` 只登记 client（`mcp.py:49-53`），`assemble_into` 单独负责写 Registry（`mcp.py:55-69`），`connect_mcp` 把两者组合成"连完即装配"（`mcp.py:77,81`）。分离让两步可独立测试和复用；组合让 agent 调一次 `connect_mcp` 就拿到立即可用的工具。

8. **整模块受 `enable_mcp` 门控**。`cli/app.py:97` 的 `if config.enable_mcp:` 把 MCPRegistry 创建、`connect_mcp` 注册一揽子包起来，关闭时零开销、零工具暴露，符合 OtterCode"机制可插拔"的整体风格。

**已知局限**：当前 `MOCK_SERVERS` 是硬编码 dict，无真实 transport——`connect_mcp` 只认表里的 server 名（`mcp.py:74-75`），不能连真实 MCP server。真实接入需要补 transport 层（stdio/SSE/WebSocket）、tool list 发现协议、以及 OAuth/鉴权。

## 六、面试可能问到的问题

**Q1：MCP 解决了什么问题？OtterCode 为什么要接 MCP？**

A：MCP 解决的是"agent 工具能力固定、无法接外部服务"的问题。内置工具集合出厂写死，但用户常需接入自己的外部能力（查文档、调内部 API、操作数据库）。每接一个就改 agent 源码不可扩展。MCP 把"工具提供方"（MCP server）和"工具消费方"（agent 作 client）解耦：外部服务以标准结构暴露工具（name/description/inputSchema/handler），agent 只要能连 server、把工具拉进自己的工具池即可。OtterCode 的具体做法是用 `mcp__{server}__{tool}` 前缀把 MCP 工具注册进**同一个 Registry**，和内置工具同池 dispatch，再提供 `connect_mcp` 元工具让 agent 运行时按需连接，避免预连所有 server。

**Q2：`mcp__` 前缀为什么必要？直接用工具原名不行吗？**

A：不行，会因为命名空间冲突出错。内置工具名是扁平的（`read_file`、`run_command`），MCP 工具如果直接用原名注册，至少两类冲突：一是和内置工具撞名（某个 MCP 工具恰好叫 `search`）；二是不同 MCP server 之间撞名（两个 server 都有 `search`）。`mcp__{server}__{tool}` 三段式前缀把 server 名编码进工具名，`mcp__docs__search` 和 `mcp__web__search` 互不冲突。附带好处是 `mcp__` 前缀让日志、权限检查、hook 一眼识别"这是外部 MCP 工具"，可以施以不同策略。`assemble_into` 里 server 名和 tool 名都先过 `normalize_mcp_name` 再拼接（`mcp.py:58-61`），保证拼出的名字只含安全字符。

**Q3：`assemble_into` 里那个 handler 闭包为什么要用默认参数 `c=client, t=td["name"]`？**

A：为了规避 Python 闭包的晚绑定（late binding）陷阱。Python 闭包捕获的是变量本身（按引用），不是定义时的值。`assemble_into` 有双层 for 循环（`mcp.py:57-59`），如果在循环里写 `lambda **kw: client.call_tool(td["name"], kw)`，所有 lambda 共享同一个循环变量 `client`、`td`。等循环结束、lambda 被调用时，这两个变量都停在最后一次迭代的值——于是所有 MCP 工具的 handler 都会调最后一个 server 的最后一个工具，结果全错。用默认参数 `c=client, t=td["name"]` 是标准解法：默认参数在函数定义时求值并绑定，每次迭代创建新 lambda，把当时的 client 和 tool name 快照进去。两个默认参数缺一不可：`c=client` 钉死外层循环的 client（否则全指向最后一个 server），`t=td["name"]` 钉死内层循环的 tool name（否则即便 client 对了工具名也全错）。

**Q4：agent 调用 `connect_mcp` 之后，新工具是怎么"立刻"变得可调用的？**

A：靠 `connect_mcp` 的 handler 在 `connect` 之后立刻调 `assemble_into(registry)`（`mcp.py:77,81`）。`connect` 只是把新 server 的 client 登记进 `MCPRegistry.clients`（`mcp.py:49-53`），不碰全局 Registry；`assemble_into` 才遍历所有 client、把工具转成带 `mcp__` 前缀的 ToolSpec 注册进全局 Registry（`mcp.py:55-69`）。两步分离但被 `connect_mcp` 组合成"连完即装配"，所以同一对话轮次内 agent 就能调刚连上的工具。`assemble_into` 是幂等的——`registry.register` 对同名 key 是覆盖写（`tools.py:25-26`），重复 `connect_mcp` 不会让工具重复堆积，只是覆盖。`tests/test_mcp.py:50-63` 端到端验证了：dispatch `connect_mcp` 后 `mcp__docs__search` 出现在 specs 里，再 dispatch 它能拿到 mock 结果。

**Q5：MCP 工具和内置工具在调度上如何统一？**

A：完全同池同路径。装配后 MCP 工具就是 Registry 里的一个 `ToolSpec`，和内置工具共用同一个 `_specs` dict（`tools.py:22-26`）。`Registry.dispatch`（`tools.py:33-43`）只按 name 取 spec、调 handler、把返回值统一成 `ToolResult`，不区分工具来源。两种 handler 返回类型都兼容：MCP 工具闭包返回 `ToolResult`（`mcp.py:67`），`connect_mcp` 返回 str（`mcp.py:82`），dispatch 用 `isinstance(out, ToolResult)` 判断，是就直接用、不是就 `ToolResult(str(out))` 包一层（`tools.py:39-41`）。这种"统一工具池 + 统一 dispatch"是接入外部能力的核心抽象：任何新工具源只要能产出 ToolSpec 并 register，就自动获得和内置工具一样的调度待遇。

**Q6：`inputSchema` 和 `input_schema` 的转换在哪里发生？为什么要转？**

A：在 `assemble_into` 里发生：`td.get("inputSchema", {"type": "object"})` 作为 `ToolSpec` 的第三个位置参数（`mcp.py:62-65`），对应 `ToolSpec.input_schema` 字段（`tools.py:17`）。转换的原因是命名约定不同：MCP 协议用 camelCase 的 `inputSchema`，而 OtterCode 内部用 snake_case 的 `input_schema`。`ToolSpec` 是 agent loop 给 LLM 生成 tool-use schema 的统一数据结构，`Registry.specs()`（`tools.py:28-31`）把它序列化成 `{"name", "description", "input_schema"}` 喂给模型。所以必须在装配时做这次字段重命名，让 MCP 工具的 schema 能无缝复用内置工具的 schema 通道。`get` 的缺省值 `{"type": "object"}` 兜底了没写 schema 的工具定义。

**Q7：为什么用 mock server？真实 MCP 接入还缺什么？**

A：用 mock server 是为了在不引入真实 MCP 运行时依赖的前提下，把"命名清洗 → 前缀拼接 → 闭包按值捕获 → 装配进 Registry → 统一 dispatch"这条主链路端到端跑通并测试（`tests/test_mcp.py` 覆盖了 normalize、call_tool、assemble_into、connect_mcp 全链路）。`MOCK_SERVERS`（`mcp.py:34-42`）是个本地 dict，产出物 `(tool_defs, handlers)` 结构和真实 MCP server 一致，所以机制层是真实的，只是数据源是假的。真实接入要补三层：一是 transport（stdio/SSE/WebSocket，连真实 MCP server 进程）；二是 tool list 发现协议（连上后按 MCP 协议拉取 server 暴露的工具列表，转成 `tool_defs`，并拿到 callable 作为 handler）；三是鉴权（OAuth/API key，很多企业 MCP server 需要授权）。当前 `connect_mcp` 只认 `MOCK_SERVERS` 白名单（`mcp.py:74-75`），真实接入时这层要换成 transport 连接逻辑。

**Q8：`connect_mcp` 的 handler 为什么返回 str 而不是 ToolResult？**

A：为了让测试能直接调 `spec.handler(server="docs")` 拿原始返回值。`tests/test_mcp.py:42` 写的是 `out = spec.handler(server="docs")` 然后断言 `"docs" in out.lower()`，如果 handler 返回 ToolResult，这里就要写 `out.content`，测试更啰嗦。`connect_mcp` 返回 `msg`（一段人类可读的连接信息字符串，`mcp.py:82`），是"操作反馈"而非"工具计算结果"，用 str 更自然。生产路径上这个 handler 会被 `Registry.dispatch` 调用，dispatch 的 `isinstance(out, ToolResult)` 判断会把 str 自动包成 `ToolResult`（`tools.py:39-41`），所以两种调用方式都兼容。对比之下，MCP 工具的 handler 闭包返回 `ToolResult`（`mcp.py:67`），因为那才是 dispatch 期望的"工具执行结果"语义——区分"元操作反馈（str）"和"工具结果（ToolResult）"两种返回类型，是这个模块里一个有意的小设计。
