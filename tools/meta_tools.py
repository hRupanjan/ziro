"""Meta-tools: search_tools + load_tools — the progressive-loading discovery surface."""

from __future__ import annotations

from typing import Annotated

from langchain_core.messages import ToolMessage
from langchain_core.tools import InjectedToolCallId, tool
from langgraph.prebuilt import InjectedState
from langgraph.types import Command

from tools.registry import ToolDescriptor, ToolRegistry


def _render_catalog(hits: list[ToolDescriptor]) -> str:
    if not hits:
        return (
            "No tools matched. Try broader keywords, "
            "or use load_tools([\"namespace:name\"]) with an exact name."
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


def make_meta_tools(registry: ToolRegistry, search_k: int = 5) -> list:
    @tool
    def search_tools(query: str) -> str:
        """Find available (deferred) tools by capability keyword.
        Returns qualified names, descriptions, and arg signatures.
        Then call load_tools([...]) to activate them before calling."""
        hits = registry.search(query, k=search_k)
        return _render_catalog(hits)

    @tool
    def load_tools(
        names: list[str],
        tool_call_id: Annotated[str, InjectedToolCallId],
        state: Annotated[dict, InjectedState],
    ) -> Command:
        """Activate deferred tools by name so they become callable this turn.
        Accepts qualified names ('namespace:tool') or unambiguous raw names.
        Activated tools persist for the rest of this thread."""
        current_set: set[str] = set(state.get("active_tools", []))
        valid: list[str] = []
        rejected: list[str] = []

        for name in names:
            qname = registry.resolve_qualified_name(name)
            if qname and qname not in current_set:
                valid.append(qname)
                current_set.add(qname)
            elif qname and qname in current_set:
                pass  # already active; idempotent
            else:
                rejected.append(name)

        parts: list[str] = []
        if valid:
            parts.append(f"Activated: {', '.join(valid)}")
        if rejected:
            parts.append(f"Not found (check name with search_tools): {', '.join(rejected)}")
        if not valid and not rejected:
            parts.append("No names provided.")
        ack = ". ".join(parts) if parts else "Done."

        return Command(update={
            "active_tools": valid,
            "messages": [ToolMessage(ack, tool_call_id=tool_call_id)],
        })

    return [search_tools, load_tools]
