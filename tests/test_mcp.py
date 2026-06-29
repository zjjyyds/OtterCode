from __future__ import annotations
from ottercode.mcp import (MCPClient, MCPRegistry, normalize_mcp_name,
                           mcp_connect_spec, MOCK_SERVERS)
from ottercode.core.tools import Registry


def test_normalize_replaces_invalid_chars():
    assert normalize_mcp_name("docs.search") == "docs_search"
    assert normalize_mcp_name("ok-name_1") == "ok-name_1"


def test_mcp_client_call_tool():
    client = MCPClient("docs")
    client.register([{"name": "search", "description": "search docs",
                      "inputSchema": {"type": "object",
                                      "properties": {"query": {"type": "string"}},
                                      "required": ["query"]}}],
                    {"search": lambda query: f"found {query}"})
    assert client.call_tool("search", {"query": "python"}) == "found python"


def test_assemble_into_registers_prefixed_tools():
    mcp_reg = MCPRegistry()
    mcp_reg.connect("docs",
                    [{"name": "search", "description": "search docs",
                      "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}},
                                      "required": ["query"]}}],
                    {"search": lambda query: f"r:{query}"})
    reg = Registry()
    count = mcp_reg.assemble_into(reg)
    assert count == 1
    names = {s["name"] for s in reg.specs()}
    assert "mcp__docs__search" in names
    result = reg.dispatch("mcp__docs__search", {"query": "x"})
    assert result.content == "r:x"


def test_connect_mcp_tool_connects_mock_server():
    mcp_reg = MCPRegistry()
    reg = Registry()
    spec = mcp_connect_spec(mcp_reg, reg)
    out = spec.handler(server="docs")
    assert "docs" in out.lower() or "connect" in out.lower()
    assert "docs" in mcp_reg.clients
    # connecting assembled the mock server's tools into the live registry
    names = {s["name"] for s in reg.specs()}
    assert any(n.startswith("mcp__docs__") for n in names)


def test_connect_mcp_dispatches_assembled_tool():
    # End-to-end: dispatching connect_mcp must place an mcp__docs__search tool
    # in the live registry, and dispatching that tool returns the mock result.
    mcp_reg = MCPRegistry()
    reg = Registry()
    reg.register(mcp_connect_spec(mcp_reg, reg))
    # the agent calls connect_mcp
    result = reg.dispatch("connect_mcp", {"server": "docs"})
    assert "docs" in result.content.lower()
    # the prefixed tool is now live and callable
    names = {s["name"] for s in reg.specs()}
    assert "mcp__docs__search" in names
    search_result = reg.dispatch("mcp__docs__search", {"query": "python"})
    assert search_result.content == "docs results for python"
    assert search_result.is_error is False