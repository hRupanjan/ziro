"""An MCP tool that answers with an error did run: it is not a lost connection, and is never called again."""
from __future__ import annotations

import pytest
from langchain_core.messages import ToolMessage
from langchain_mcp_adapters.tools import convert_mcp_tool_to_langchain_tool
from mcp.types import CallToolResult, TextContent, Tool

from ziro.tools.mcp_client import _wrap_timeout
from ziro.tools.mcp_manager import McpManager
from ziro.tools.registry import ToolRegistry


@pytest.mark.parametrize("fails_with,calls_made,status", [("tool error", 1, "error"), ("lost connection", 2, "success")])
async def test_only_a_lost_connection_is_retried(monkeypatch, fails_with, calls_made, status):
    calls: list[str] = []

    class Session:
        async def call_tool(self, name, *_a, **_k):
            calls.append(name)
            if fails_with == "lost connection" and len(calls) == 1:
                raise ConnectionError("closed")
            return CallToolResult(content=[TextContent(type="text", text="answer")], isError=fails_with == "tool error")

    def made():
        spec = Tool(name="act", description="Act.", inputSchema={"type": "object", "properties": {}})
        return _wrap_timeout(convert_mcp_tool_to_langchain_tool(Session(), spec), 5.0)  # type: ignore[arg-type]

    manager = McpManager(ToolRegistry(), {})

    async def reconnected(*_a):
        return made()

    monkeypatch.setattr(manager, "_reconnect_for_retry", reconnected)
    act = manager._wrap_reconnect(made(), "srv", 0)
    out = await act.ainvoke({"type": "tool_call", "name": "act", "id": "c1", "args": {}})
    assert isinstance(out, ToolMessage) and out.status == status and "answer" in str(out.content)
    assert len(calls) == calls_made
