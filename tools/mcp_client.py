"""MCP server connection management and tool ingestion.

Connects to each enabled server declared in mcp_servers.yaml, fetches tool
metadata, applies per-server allowlists, and returns plain LangChain BaseTools.

Design decisions:
- Tool listing is eager (on startup), tool *binding* remains lazy — metadata is
  fetched once so the registry can embed/search it, but MCP tools are never bound
  to the LLM until the model calls load_tools().
- Each MultiServerMCPClient.get_tools() call opens a fresh session and closes it;
  no long-lived connections are held between turns.
- A server that is down logs a warning and is skipped; the rest of the registry
  is unaffected. MCP failures are never fatal.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Union

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.sessions import (
    SSEConnection,
    StdioConnection,
    StreamableHttpConnection,
    WebsocketConnection,
)

logger = logging.getLogger(__name__)

_MCPConnection = Union[StdioConnection, SSEConnection, StreamableHttpConnection, WebsocketConnection]


def _build_connection(cfg: dict[str, Any]) -> _MCPConnection:
    """Convert one mcp_servers.yaml server entry to a langchain-mcp-adapters connection dict."""
    transport = cfg.get("transport", "stdio")
    if transport == "stdio":
        stdio: StdioConnection = {
            "transport": "stdio",
            "command": cfg["command"],
            "args": cfg.get("args", []),
        }
        if "env" in cfg:
            stdio["env"] = cfg["env"]
        return stdio
    elif transport == "sse":
        sse: SSEConnection = {"transport": "sse", "url": cfg["url"]}
        if "headers" in cfg:
            sse["headers"] = cfg["headers"]
        return sse
    elif transport == "streamable_http":
        http: StreamableHttpConnection = {"transport": "streamable_http", "url": cfg["url"]}
        if "headers" in cfg:
            http["headers"] = cfg["headers"]
        return http
    else:
        raise ValueError(f"Unknown MCP transport: {transport!r}")


async def _fetch_one(client: Any, server_name: str) -> list[BaseTool]:
    """Fetch tools from one server. Returns [] on any error so failures are non-fatal."""
    try:
        tools: list[BaseTool] = await client.get_tools(server_name=server_name)
        logger.info("MCP '%s': fetched %d tool(s)", server_name, len(tools))
        return tools
    except Exception as exc:
        logger.warning("MCP '%s' unavailable — skipping. Reason: %s", server_name, exc)
        return []


def _apply_allowlist(tools: list[BaseTool], allowlist: list[str] | None) -> list[BaseTool]:
    if not allowlist:
        return tools
    allowed = set(allowlist)
    filtered = [t for t in tools if t.name in allowed]
    missing = allowed - {t.name for t in filtered}
    if missing:
        logger.warning("Allowlist names not found in server response: %s", missing)
    return filtered


async def build_mcp_tools(
    mcp_config: dict[str, Any] | None = None,
) -> dict[str, list[BaseTool]]:
    """Connect to all enabled MCP servers and return {server_name: [BaseTool]}.

    Args:
        mcp_config: Parsed mcp_servers.yaml dict. If None, loads from disk.

    Returns:
        Mapping from server name to the (allowlist-filtered) list of its BaseTools.
        Servers that fail to connect are omitted from the result (non-fatal).
    """
    if mcp_config is None:
        from config import load_mcp_config
        mcp_config = load_mcp_config()

    servers_cfg: dict[str, dict[str, Any]] = mcp_config.get("servers", {})
    enabled = {
        name: cfg
        for name, cfg in servers_cfg.items()
        if cfg.get("enabled", True) is not False
    }
    if not enabled:
        return {}

    from langchain_mcp_adapters.client import MultiServerMCPClient

    connections: dict[str, _MCPConnection] = {}
    for name, cfg in enabled.items():
        try:
            connections[name] = _build_connection(cfg)
        except (KeyError, ValueError) as exc:
            logger.warning("MCP '%s': invalid config — skipping. %s", name, exc)

    if not connections:
        return {}

    client = MultiServerMCPClient(connections)

    # Fetch all servers concurrently; individual failures are caught inside _fetch_one.
    tasks = [_fetch_one(client, name) for name in connections]
    fetched: list[list[BaseTool]] = await asyncio.gather(*tasks)

    result: dict[str, list[BaseTool]] = {}
    for server_name, tools in zip(connections, fetched):
        cfg = enabled[server_name]
        allowlist: list[str] | None = cfg.get("allowlist") or None
        result[server_name] = _apply_allowlist(tools, allowlist)

    return result
