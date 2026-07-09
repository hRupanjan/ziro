"""Tool description indexer — embeds all registry descriptors into the 'tools' collection.

Usage:
    python -m tools.indexer
"""

from __future__ import annotations

from ziro.tools.registry import ToolRegistry


def index_tool_descriptions(registry: ToolRegistry, collection: str = "tools") -> int:
    """Embed all descriptors in *registry* into the given vector-store collection.

    Thin convenience wrapper around :meth:`ToolRegistry.index_descriptions` that
    prints progress, suitable for calling from other scripts.
    """
    count = registry.index_descriptions(collection=collection)
    print(f"Indexed {count} tool description chunks into '{collection}'")
    return count


if __name__ == "__main__":
    from langgraph.store.memory import InMemoryStore

    from ziro.graph.nodes import make_memory_tools
    from ziro.rag.retriever import make_rag_tools

    _store = InMemoryStore()
    _registry = ToolRegistry()
    for _t in make_rag_tools():
        _registry.register(_t, "rag")
    for _t in make_memory_tools(_store):
        _registry.register(_t, "memory")

    index_tool_descriptions(_registry)
