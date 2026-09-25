"""ToolRegistry — single source of truth for all tools (local + future MCP)."""

from __future__ import annotations

from typing import Literal

from langchain_core.tools import BaseTool
from pydantic import BaseModel

_TOOLS_COLLECTION = "tools"

# Tools whose replies name follow-up tools: a spawn/dispatch hands back a handle
# and tells the agent to call read_subagent / kill_subagent on it. Wherever the
# first is bound, the follow-ups come too, or that instruction hits "not active".
_SUBAGENT_FOLLOWUPS = ("subagent:read_subagent", "subagent:kill_subagent")
COMPANIONS: dict[str, tuple[str, ...]] = {
    "subagent:spawn_subagent": _SUBAGENT_FOLLOWUPS,
    "subagent:dispatch_subagents": _SUBAGENT_FOLLOWUPS,
}


class ToolDescriptor(BaseModel):
    qualified_name: str   # "namespace:tool_name"
    name: str
    namespace: str
    description: str
    source: Literal["local", "mcp"] = "local"
    args_summary: str = ""


def _build_args_summary(tool: BaseTool) -> str:
    try:
        schema: dict = {}
        props: dict = {}
        # get_input_schema() is typed as a v2 OR v1 model class (langchain still
        # supports both); v1 has .schema() instead of .model_json_schema().
        #
        # Duck-type rather than issubclass: this is handed a class in normal
        # langchain use but an instance in some adapters, and issubclass RAISES
        # TypeError on a non-class. Raising here would abort the args_schema and
        # tool_call_schema fallbacks below, which exist precisely to recover the
        # summary when the input schema is empty or oddly shaped. Isolating this
        # step in its own try keeps a surprising shape from costing us the whole
        # summary, which is the exact bug this block has now caused twice.
        try:
            model = tool.get_input_schema()
            if hasattr(model, "model_json_schema"):      # pydantic v2
                schema = model.model_json_schema()
            elif callable(getattr(model, "schema", None)):  # pydantic v1
                schema = model.schema()
            props = schema.get("properties", {})
        except Exception:
            schema, props = {}, {}
        # MCP tools (langchain_mcp_adapters) set args_schema to the raw JSON-schema
        # *dict* (tool.inputSchema), not a pydantic model — use it directly. Older
        # pydantic-model schemas expose .schema(); fall back to that.
        if not props:
            raw = getattr(tool, "args_schema", None)
            if isinstance(raw, dict):
                props = raw.get("properties", {})
                schema = raw
            elif raw is not None:
                try:
                    raw_schema = raw.schema() if callable(getattr(raw, "schema", None)) else {}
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
            f"{n}{'?' if n not in required else ''}: {_schema_type(info)}"
            for n, info in props.items()
        ]
        return ", ".join(parts)
    except Exception:
        return ""


def _schema_type(info: dict) -> str:
    """Best-effort type label for one JSON-schema property, resolving the common
    ``anyOf: [{type: X}, {type: null}]`` (optional) shape MCP servers emit."""
    t = info.get("type")
    if isinstance(t, list):  # e.g. ["string", "null"]
        t = next((x for x in t if x != "null"), None)
    if not t:
        for variant in info.get("anyOf", info.get("oneOf", [])):
            vt = variant.get("type")
            if vt and vt != "null":
                t = vt
                break
    return t or "any"


class ToolRegistry:
    """Registry + Facade over all tools regardless of origin."""

    def __init__(self) -> None:
        self._tools: dict[str, BaseTool] = {}
        self._descriptors: dict[str, ToolDescriptor] = {}
        # F09 Subagents: a restricted view (see ``view``) installs an allow predicate
        # here; the full registry allows everything.
        self._allow = lambda qname: True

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

    def unregister(self, qualified_name: str) -> None:
        """Remove a single tool by qualified name (no-op if absent)."""
        self._tools.pop(qualified_name, None)
        self._descriptors.pop(qualified_name, None)

    def namespaces(self) -> set[str]:
        """The set of namespaces with at least one registered tool (F21)."""
        return {d.namespace for d in self._descriptors.values()}

    def unregister_namespace(self, namespace: str) -> list[str]:
        """Remove every tool under a namespace. Returns the removed qualified names.

        Used by ``reingest_mcp_server`` (F18) so a reconnect replaces a server's
        tools wholesale rather than accumulating duplicates.
        """
        removed = [q for q, d in self._descriptors.items() if d.namespace == namespace]
        for q in removed:
            self.unregister(q)
        return removed

    def index_descriptions(self, collection: str = _TOOLS_COLLECTION) -> int:
        """Embed all registered tool descriptors into the tools vector-store collection.

        Re-indexes on every call — cheap for small registries, ensures freshness.
        Invalidates the retriever cache so the next search() picks up the new index.
        """
        from langchain_core.documents import Document
        from ziro.rag.indexer import index_raw_documents
        from ziro.rag.retriever import _CACHE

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

    def search(self, query: str, k: int = 5, allow=None) -> list[ToolDescriptor]:
        """Semantic search over embedded tool descriptions; keyword fallback if index unavailable.

        ``allow`` (optional predicate over qualified name) filters hits so a child's
        progressive discovery can never surface a tool outside its intersected rights
        (F09). When ``None``, the registry's own ``_allow`` predicate is used (the full
        registry allows everything; a restricted ``view`` narrows it).
        """
        allow = allow if allow is not None else self._allow

        # A query that IS a tool name gets that tool first. Semantic search alone
        # missed it: search_tools("read_subagent") surfaced web_fetch in a live eval,
        # since a bare identifier embeds nowhere near the tool's description.
        exact = self.resolve_qualified_name(query.strip())
        pinned = (
            [self._descriptors[exact]]
            if exact in self._descriptors and allow(exact)
            else []
        )

        from ziro.core.embeddings import EmbState, get_provider
        from ziro.rag.retriever import _load_vectorstore

        # F24 "defer, don't degrade": while the embedding model is warming, BLOCK
        # until it is ready and use the real semantic index — never the keyword
        # fallback (that would return a worse result than the same query a moment
        # later). The keyword fallback is reached only when embeddings are
        # permanently unavailable (FAILED) or the index genuinely won't load.
        provider = get_provider()
        if provider.state is EmbState.WARMING:
            provider.wait_ready()
        vs = None if provider.state is EmbState.FAILED else _load_vectorstore(_TOOLS_COLLECTION)
        if vs is not None:
            # Over-fetch then filter so the allow predicate doesn't starve results.
            results = vs.similarity_search(query, k=k * 3)
            descriptors = [
                self._descriptors[doc.metadata["qualified_name"]]
                for doc in results
                if doc.metadata.get("qualified_name") in self._descriptors
                and allow(doc.metadata["qualified_name"])
            ]
            if descriptors:
                return (pinned + [d for d in descriptors if d not in pinned])[:k]

        # Fallback: keyword match on name (+2) and description words (+0.5 each).
        q = query.lower()
        scored: list[tuple[float, ToolDescriptor]] = []
        for desc in self._descriptors.values():
            if not allow(desc.qualified_name):
                continue
            score = 0.0
            if q in desc.name.lower():
                score += 2.0
            for word in q.split():
                if word in desc.description.lower():
                    score += 0.5
            if score > 0:
                scored.append((score, desc))
        scored.sort(key=lambda x: -x[0])
        return (pinned + [d for _, d in scored if d not in pinned])[:k]

    def view(self, allowed: set[str]) -> "ToolRegistry":
        """Return a restricted facade exposing only the ``allowed`` qualified names.

        F09 permission inheritance: ``allowed`` is the intersection of the child
        profile's tool policy and the parent's *current* rights (inherit, never
        widen). The facade shares the SAME ``_tools`` backing dict (no duplication);
        only ``_descriptors`` and ``_allow`` are narrowed, so a child's
        ``search_tools`` / ``load_tools`` (via the allow predicate) can never surface
        or activate an out-of-rights tool.
        """
        v = ToolRegistry()
        v._tools = self._tools  # shared backing store
        v._descriptors = {q: d for q, d in self._descriptors.items() if q in allowed}
        v._allow = lambda qname: qname in allowed
        return v

    def expand(self, names: list[str]) -> list[str]:
        """Expand namespace tokens into concrete qualified tool names.

        Supports three token shapes, so a subagent ``*.agent.md`` can declare
        permissions as whole namespaces or individual tools:

        - ``"ns:tool"`` — a concrete qualified name → passed through as-is.
        - ``"ns:*"`` or a bare ``"ns"`` (no colon) — a namespace → expanded to every
          qualified name registered under that namespace (in *this* registry/view, so
          a restricted view only yields the tools it actually exposes).

        A concrete name also pulls in its ``COMPANIONS``.

        Order is preserved and duplicates are removed. Unknown concrete names pass
        through unchanged (``get`` drops them harmlessly).
        """
        namespaces = {d.namespace for d in self._descriptors.values()}
        out: list[str] = []
        seen: set[str] = set()

        def _add(qname: str) -> None:
            if qname not in seen:
                seen.add(qname)
                out.append(qname)

        for name in names:
            ns: str | None = None
            if ":" not in name and name in namespaces:
                ns = name
            elif name.endswith(":*"):
                ns = name[:-2]
            if ns is not None:
                for q in sorted(self._descriptors):
                    if self._descriptors[q].namespace == ns:
                        _add(q)
            else:
                _add(name)
                for companion in COMPANIONS.get(name, ()):
                    _add(companion)
        return out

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
