from __future__ import annotations
import re
from ottercode.core.tools import ToolSpec, ToolResult

_INVALID = re.compile(r'[^a-zA-Z0-9_-]')


def normalize_mcp_name(name: str) -> str:
    return _INVALID.sub('_', name)


class MCPClient:
    def __init__(self, name: str):
        self.name = name
        self.tools: list[dict] = []
        self._handlers: dict[str, callable] = {}

    def register(self, tool_defs: list[dict], handlers: dict) -> None:
        for td in tool_defs:
            self.tools.append(td)
        self._handlers.update(handlers)

    def call_tool(self, tool_name: str, args: dict) -> str:
        h = self._handlers.get(tool_name)
        if not h:
            return f"Unknown MCP tool: {tool_name}"
        try:
            return str(h(**args))
        except Exception as e:
            return f"Error: {e}"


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


class MCPRegistry:
    def __init__(self):
        self.clients: dict[str, MCPClient] = {}

    def connect(self, name: str, tool_defs: list[dict], handlers: dict) -> str:
        client = MCPClient(name)
        client.register(tool_defs, handlers)
        self.clients[name] = client
        return f"Connected MCP server {name} ({len(tool_defs)} tools)"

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