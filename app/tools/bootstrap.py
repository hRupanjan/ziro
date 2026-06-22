"""Registry bootstrap — wire local tools + MCP tools into one ToolRegistry.

Usage pattern (in main.py):

    registry = build_local_registry(store)
    mcp_tools = await build_mcp_tools()    # tools/mcp_client.py
    ingest_mcp_tools(registry, mcp_tools)
    graph = build_graph(llm, store, checkpointer, registry=registry)

build_graph() also calls this automatically when no registry is passed,
producing a local-only registry (useful for tests and offline runs).
"""

from __future__ import annotations

from langchain_core.tools import BaseTool
from langgraph.store.base import BaseStore

from app.tools.registry import ToolRegistry


def build_local_registry(store: BaseStore) -> ToolRegistry:
    """Create a ToolRegistry populated with all local (non-MCP) tools."""
    from app.graph.nodes import make_memory_tools
    from app.rag.retriever import make_rag_tools
    from app.tasks.tools import make_todo_tools

    registry = ToolRegistry()
    for t in make_rag_tools():
        registry.register(t, "rag")
    for t in make_memory_tools(store):
        registry.register(t, "memory")
    for t in make_todo_tools():
        registry.register(t, "tasks")
    return registry


def ingest_mcp_tools(
    registry: ToolRegistry,
    mcp_tools_by_server: dict[str, list[BaseTool]],
) -> None:
    """Register MCP tools into an existing registry under their server namespaces.

    Skips servers with empty tool lists (already handled by mcp_client).
    """
    for server_name, tools in mcp_tools_by_server.items():
        for tool in tools:
            registry.register(tool, namespace=server_name, source="mcp")
        if tools:
            from loguru import logger
            logger.info(
                "Registered {} MCP tool(s) from server '{}'", len(tools), server_name
            )
