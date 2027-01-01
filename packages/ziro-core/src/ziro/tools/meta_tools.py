"""Meta-tools: search_tools, load_tools, list_tools, unload_tools — the progressive-loading discovery surface."""

from __future__ import annotations

from typing import Annotated, Callable

from langchain_core.messages import ToolMessage
from langchain_core.tools import InjectedToolCallId, tool
from langgraph.prebuilt import InjectedState
from langgraph.types import Command

from ziro.graph.state import ReplaceActiveTools
from ziro.tools.registry import COMPANIONS, ToolDescriptor, ToolRegistry


_AMBIGUOUS = "Ambiguous (use a qualified name): "


def _render_catalog(hits: list[ToolDescriptor]) -> str:
    if not hits:
        return (
            "No tools matched. Try broader keywords, "
            "or use list_tools() to browse by namespace."
        )
    lines: list[str] = []
    for d in hits:
        lines.append(
            f"- {d.qualified_name}\n"
            f"  {d.description}\n"
            f"  Args: {d.args_summary}"
        )
    lines.append(
        "\nCall load_tools([\"qualified_name\", ...]) to activate before using."
    )
    return "\n".join(lines)


def make_meta_tools(
    registry: ToolRegistry,
    search_k: int = 5,
    max_active: int = 20,
    denylist: list[str] | None = None,
    allow: Callable[[str], bool] | None = None,
    load_reply: Callable[[list[str]], str] | None = None,
) -> list:
    """``load_reply`` adds to what ``load_tools`` answers for these qualified names: how code calls them (F60)."""
    _denylist: set[str] = set(denylist or [])
    # F09 Subagents: a child graph passes the restricted view's allow predicate so
    # progressive discovery (search_tools/load_tools) cannot surface or activate a
    # tool outside the child's intersected rights. None → allow everything (parent).
    _allow: Callable[[str], bool] = allow if allow is not None else (lambda q: True)

    def _ambiguous(name: str) -> str:
        """``name -> a:name, b:name`` when several tools fit it, naming only those the policy allows; else ""."""
        found = registry.matches(name)
        allowed = [q for q in found if q not in _denylist and _allow(q)]
        return f"{name} -> {', '.join(allowed)}" if allowed and len(found) > 1 else ""

    @tool
    def search_tools(query: str) -> str:
        """Find available (deferred) tools by capability keyword.
        Returns qualified names, descriptions, and arg signatures.
        Then call load_tools([...]) to activate them before calling.
        Use list_tools() to browse all tools by namespace instead."""
        hits = registry.search(query, k=search_k, allow=_allow)
        several = _ambiguous(query.strip())
        if not several:
            return _render_catalog(hits)
        return f"{_AMBIGUOUS}{several}" + (f"\n{_render_catalog(hits)}" if hits else "")

    @tool
    def load_tools(
        names: list[str],
        tool_call_id: Annotated[str, InjectedToolCallId],
        state: Annotated[dict, InjectedState],
    ) -> Command:
        """Activate deferred tools by name so they become callable this turn.
        Accepts qualified names ('namespace:tool') or unambiguous raw names.
        Activated tools persist for the rest of this thread.
        Blocked by denylist policy; enforces max_active limit via LRU eviction."""
        current: list[str] = list(state.get("active_tools", []))
        current_set: set[str] = set(current)
        valid: list[str] = []
        rejected: list[str] = []
        denied: list[str] = []
        already_active: list[str] = []
        ambiguous: list[str] = []

        for name in names:
            qname = registry.resolve_qualified_name(name)
            if qname is None and (several := _ambiguous(name)):
                ambiguous.append(several)
            elif qname is None:
                (denied if registry.matches(name) else rejected).append(name)
            elif qname in _denylist or not _allow(qname):
                denied.append(name)
            elif qname not in current_set:
                valid.append(qname)
                current_set.add(qname)
                for extra in COMPANIONS.get(qname, ()):
                    if (
                        extra not in current_set
                        and registry.resolve_qualified_name(extra) == extra
                        and extra not in _denylist
                        and _allow(extra)
                    ):
                        valid.append(extra)
                        current_set.add(extra)
            else:
                already_active.append(qname)

        # LRU eviction: trim oldest from front when adding valid would exceed max_active
        combined = current + valid
        use_replace = False
        if len(combined) > max_active:
            overflow = len(combined) - max_active
            combined = combined[overflow:]
            use_replace = True

        parts: list[str] = []
        if valid:
            parts.append(f"Activated: {', '.join(valid)}")
        if already_active:
            parts.append(f"Already active (callable now): {', '.join(already_active)}")
        if denied:
            parts.append(f"Blocked by policy: {', '.join(denied)}")
        if ambiguous:
            parts.append(_AMBIGUOUS + "; ".join(ambiguous))
        if rejected:
            parts.append(f"Not found (check name with search_tools): {', '.join(rejected)}")
        if use_replace:
            evicted = len(current) + len(valid) - len(combined)
            parts.append(f"Evicted {evicted} oldest tool(s) to stay within max_active={max_active}")
        if not parts:
            parts.append("No names provided.")
        ack = ". ".join(parts)
        if load_reply is not None:
            ack += load_reply([q for q in valid + already_active if q in combined])

        update: dict = {"messages": [ToolMessage(ack, tool_call_id=tool_call_id)]}
        if use_replace:
            update["active_tools"] = ReplaceActiveTools(combined)
        else:
            update["active_tools"] = valid
        return Command(update=update)

    @tool
    def list_tools(namespace: str = "") -> str:
        """List all available deferred tools, optionally filtered by namespace.
        Pass namespace='' (empty string) to list every namespace.
        Use search_tools() for keyword/semantic discovery; list_tools() for browsing."""
        all_desc = [d for d in registry.all_descriptors() if _allow(d.qualified_name)]
        if namespace:
            all_desc = [d for d in all_desc if d.namespace == namespace]
        if not all_desc:
            hint = f"No tools in namespace '{namespace}'." if namespace else "No tools registered."
            return hint

        by_ns: dict[str, list[ToolDescriptor]] = {}
        for d in all_desc:
            by_ns.setdefault(d.namespace, []).append(d)

        lines: list[str] = []
        for ns, descs in sorted(by_ns.items()):
            lines.append(f"### {ns}")
            for d in descs:
                lines.append(f"  - {d.qualified_name}: {d.description[:100]}")
        lines.append("\nUse load_tools([\"qualified_name\"]) to activate.")
        return "\n".join(lines)

    @tool
    def unload_tools(
        names: list[str],
        tool_call_id: Annotated[str, InjectedToolCallId],
        state: Annotated[dict, InjectedState],
    ) -> Command:
        """Deactivate previously loaded tools to free context for the current thread.
        Accepts qualified names ('namespace:tool') or unambiguous raw names.
        Use when switching tasks and the current active set is no longer needed."""
        current: list[str] = list(state.get("active_tools", []))
        to_remove: set[str] = set()
        not_active: list[str] = []
        ambiguous: list[str] = []

        for name in names:
            qname = registry.resolve_qualified_name(name)
            if qname and qname in current:
                to_remove.add(qname)
            elif several := _ambiguous(name):
                ambiguous.append(several)
            else:
                not_active.append(name)

        new_active = [n for n in current if n not in to_remove]

        parts: list[str] = []
        if to_remove:
            parts.append(f"Unloaded: {', '.join(sorted(to_remove))}")
        if ambiguous:
            parts.append(_AMBIGUOUS + "; ".join(ambiguous))
        if not_active:
            parts.append(f"Not active (skipped): {', '.join(not_active)}")
        if not parts:
            parts.append("No names provided.")
        ack = ". ".join(parts)

        return Command(update={
            "active_tools": ReplaceActiveTools(new_active),
            "messages": [ToolMessage(ack, tool_call_id=tool_call_id)],
        })

    return [search_tools, load_tools, list_tools, unload_tools]
