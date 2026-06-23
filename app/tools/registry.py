"""ToolRegistry — single source of truth for all tools (local + future MCP)."""

from __future__ import annotations

from typing import Literal

from langchain_core.tools import BaseTool
from pydantic import BaseModel

_TOOLS_COLLECTION = "tools"


class ToolDescriptor(BaseModel):
    qualified_name: str   # "namespace:tool_name"
    name: str
    namespace: str
    description: str
    source: Literal["local", "mcp"] = "local"
    args_summary: str = ""


def _build_args_summary(tool: BaseTool) -> str:
    try:
        schema = tool.get_input_schema().model_json_schema()
        props = schema.get("properties", {})
        # MCP tools expose their schema via tool.args_schema.schema() instead;
        # fall back to it when the pydantic input schema is empty.
        if not props:
            raw = getattr(tool, "args_schema", None)
            if raw is not None:
                try:
                    raw_schema = raw.schema() if callable(raw.schema) else {}
                    props = raw_schema.get("properties", {})
                    schema = raw_schema
                except Exception:
                    pass
        if not props:
            # Last resort: try tool.tool_call_schema if present (langchain_mcp_adapters)
            tcs = getattr(tool, "tool_call_schema", None)
            if tcs is not None:
                try:
                    tcs_schema = tcs.model_json_schema() if hasattr(tcs, "model_json_schema") else {}
                    props = tcs_schema.get("properties", {})
                    schema = tcs_schema
                except Exception:
                    pass
        if not props:
            return "(no args)"
        required = set(schema.get("required", []))
        parts = [
            f"{n}{'?' if n not in required else ''}: {info.get('type', 'any')}"
            for n, info in props.items()
        ]
        return ", ".join(parts)
    except Exception:
        return ""


class ToolRegistry:
    """Registry + Facade over all tools regardless of origin."""

    def __init__(self) -> None:
        self._tools: dict[str, BaseTool] = {}
        self._descriptors: dict[str, ToolDescriptor] = {}

    def register(self, tool: BaseTool, namespace: str, source: Literal["local", "mcp"] = "local") -> None:
        qname = f"{namespace}:{tool.name}"
        self._tools[qname] = tool
        self._descriptors[qname] = ToolDescriptor(
            qualified_name=qname,
            name=tool.name,
            namespace=namespace,
            description=tool.description or "",
            source=source,
            args_summary=_build_args_summary(tool),
        )

    def index_descriptions(self, collection: str = _TOOLS_COLLECTION) -> int:
        """Embed all registered tool descriptors into the tools vector-store collection.

        Re-indexes on every call — cheap for small registries, ensures freshness.
        Invalidates the retriever cache so the next search() picks up the new index.
        """
        from langchain_core.documents import Document
        from app.rag.indexer import index_raw_documents
        from app.rag.retriever import _CACHE

        docs = [
            Document(
                page_content=f"{d.name}: {d.description}",
                metadata={
                    "qualified_name": d.qualified_name,
                    "name": d.name,
                    "namespace": d.namespace,
                    "args_summary": d.args_summary,
                },
            )
            for d in self._descriptors.values()
        ]
        count = index_raw_documents(docs, collection=collection)
        # Invalidate stale cache entry so search() re-loads the fresh index.
        _CACHE.pop(collection, None)
        return count

    def source_of(self, qualified_name: str) -> str:
        """Tool origin ("local" | "mcp") for a qualified name; "local" if unknown."""
        d = self._descriptors.get(qualified_name)
        return d.source if d else "local"

    def resolve_qualified_name(self, name: str) -> str | None:
        """Qualified name for a raw or qualified input; None if ambiguous or missing."""
        if name in self._tools:
            return name
        matches = [qn for qn in self._tools if qn.split(":", 1)[1] == name]
        return matches[0] if len(matches) == 1 else None

    def search(self, query: str, k: int = 5) -> list[ToolDescriptor]:
        """Semantic search over embedded tool descriptions; keyword fallback if index unavailable."""
        from app.rag.retriever import _load_vectorstore

        vs = _load_vectorstore(_TOOLS_COLLECTION)
        if vs is not None:
            results = vs.similarity_search(query, k=k)
            descriptors = [
                self._descriptors[doc.metadata["qualified_name"]]
                for doc in results
                if doc.metadata.get("qualified_name") in self._descriptors
            ]
            if descriptors:
                return descriptors

        # Fallback: keyword match on name (+2) and description words (+0.5 each).
        q = query.lower()
        scored: list[tuple[float, ToolDescriptor]] = []
        for desc in self._descriptors.values():
            score = 0.0
            if q in desc.name.lower():
                score += 2.0
            for word in q.split():
                if word in desc.description.lower():
                    score += 0.5
            if score > 0:
                scored.append((score, desc))
        scored.sort(key=lambda x: -x[0])
        return [d for _, d in scored[:k]]

    def select(self, names: list[str]) -> list[BaseTool]:
        """Resolve qualified or unambiguous raw names to BaseTool objects."""
        result: list[BaseTool] = []
        for name in names:
            qname = self.resolve_qualified_name(name)
            if qname:
                result.append(self._tools[qname])
        return result

    def get(self, qualified_names: list[str]) -> list[BaseTool]:
        """Return tools for the given qualified names (from active_tools state)."""
        return [self._tools[n] for n in qualified_names if n in self._tools]

    def all_descriptors(self) -> list[ToolDescriptor]:
        return list(self._descriptors.values())
