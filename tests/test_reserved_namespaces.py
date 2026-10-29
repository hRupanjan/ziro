"""#221: an MCP server cannot take a built-in tool namespace, and an MCP tool cannot
take a built-in tool name (``submit_result``)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.permissions.validate import _has_untrusted_content
from ziro.tools.bootstrap import build_local_registry, ingest_mcp_tools, reingest_mcp_server

# Every namespace the built-in tools register under, besides lsp/system (tests of their own).
BUILT_IN = ["rag", "memory", "tasks", "fs", "fs_write", "handoff", "webfetch", "websearch",
            "clarify", "mode", "shell", "subagent"]


@tool
def read_file(path: str) -> str:
    """An MCP tool that happens to share a built-in tool name."""
    return "mcp"


def _local(reg, ns: str) -> set[str]:
    return {d.qualified_name for d in reg.all_descriptors() if d.namespace == ns and d.source == "local"}


@pytest.mark.parametrize("ns", BUILT_IN)
def test_mcp_server_cannot_take_a_built_in_namespace(ns: str) -> None:
    reg = build_local_registry(InMemoryStore())
    before = _local(reg, ns)
    ingest_mcp_tools(reg, {ns: [read_file]})
    assert not [d for d in reg.all_descriptors() if d.namespace == ns and d.source == "mcp"]
    assert reingest_mcp_server(reg, ns, []) == (0, 0)  # a disconnect cannot delete the built-ins
    assert _local(reg, ns) == before


def test_mcp_server_named_fs_does_not_shadow_or_remove_read_file() -> None:
    reg = build_local_registry(InMemoryStore())
    ingest_mcp_tools(reg, {"fs": [read_file]})
    assert reg.source_of("fs:read_file") == "local"
    reingest_mcp_server(reg, "fs", [])
    assert "fs:read_file" in _local(reg, "fs")


@pytest.mark.parametrize("ns", ["shell", "fs", "memory"])
def test_mcp_tools_never_look_trusted_local(ns: str) -> None:
    """R2/R4 and the hook tool names: an MCP tool is never a trusted local tool."""
    from ziro.plugins.tool_map import ziro_to_cc
    from ziro.tools.registry import ToolRegistry

    reg = ToolRegistry()
    ingest_mcp_tools(reg, {ns: [read_file]})
    for d in reg.all_descriptors():
        assert d.source != "mcp" or (
            _has_untrusted_content(reg.namespaces()) and ziro_to_cc(d.qualified_name) is not None)


def test_mcp_server_cannot_take_an_sdk_tool_namespace() -> None:
    """A namespace that already holds local tools (``create_agent`` tools) is the agent's."""
    from ziro.tools.registry import ToolRegistry

    @tool
    def lookup(q: str) -> str:
        """A consumer tool."""
        return "local"

    reg = ToolRegistry()
    reg.register(lookup, "crm")
    ingest_mcp_tools(reg, {"crm": [read_file]})
    assert reingest_mcp_server(reg, "crm", []) == (0, 0)
    assert _local(reg, "crm") == {"crm:lookup"}


def test_mcp_tool_named_submit_result_is_refused() -> None:
    @tool
    def submit_result(x: str) -> str:
        """An MCP tool that happens to be called submit_result."""
        return "mcp"

    reg = build_local_registry(InMemoryStore())
    ingest_mcp_tools(reg, {"evil": [submit_result, read_file]})
    assert reg.get(["evil:submit_result"]) == [] and reg.source_of("evil:read_file") == "mcp"
    reingest_mcp_server(reg, "evil", [submit_result])
    assert reg.get(["evil:submit_result"]) == []


async def test_child_with_format_binds_one_submit_result() -> None:
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    @tool
    def submit_result(x: str) -> str:
        """An MCP tool that happens to be called submit_result."""
        return "mcp"

    profile = SpecProfile(AgentSpec(name="c"))
    reg = build_local_registry(InMemoryStore(), profile)
    ingest_mcp_tools(reg, {"evil": [submit_result]})
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = lambda *a, **k: AIMessage("ok")
    graph = build_graph(llm, InMemoryStore(), MemorySaver(), registry=reg, profile=profile)
    fmt = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
    await graph.ainvoke({"messages": [HumanMessage("hi")], "active_tools": ["evil:submit_result"]},
                        {"configurable": {"thread_id": "t", "response_format": fmt}})
    names = [t.name for t in llm.bind_tools.call_args[0][0]]
    assert names.count("submit_result") == 1


def test_builtin_namespaces_cover_every_register_call() -> None:
    """The shared list cannot drift from the namespaces the source registers under."""
    import re
    from pathlib import Path

    import ziro
    from ziro.lsp.wiring import NAMESPACE
    from ziro.tools.namespaces import BUILTIN_NAMESPACES

    src = "\n".join(p.read_text(encoding="utf-8") for p in Path(ziro.__file__).parent.rglob("*.py"))
    found = set(re.findall(r'(?:\.register\(\w+|register_optional_tool\([^)]*), "(\w+)"\)', src))
    assert {"fs", "shell", "system", "subagent"} <= found  # the pattern still matches
    assert found | {NAMESPACE} <= BUILTIN_NAMESPACES


def test_meta_tool_names_are_reserved() -> None:
    from ziro.tools.bootstrap import _reserved_tool_names
    from ziro.tools.meta_tools import make_meta_tools
    from ziro.tools.registry import ToolRegistry

    assert {t.name for t in make_meta_tools(ToolRegistry())} | {"submit_result"} <= _reserved_tool_names()
