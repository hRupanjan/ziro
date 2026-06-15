"""Tests for ToolRegistry, meta-tools, DynamicToolNode, and state reducer."""

import pytest
from langchain_core.tools import StructuredTool
from langgraph.store.memory import InMemoryStore

from agent.state import _merge_unique
from tools.registry import ToolDescriptor, ToolRegistry


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_tool(name: str, description: str = ""):
    def fn(query: str) -> str:
        return f"result from {name}"
    return StructuredTool.from_function(
        fn, name=name, description=description or f"Does {name} things."
    )


# ---------------------------------------------------------------------------
# ToolRegistry — register / resolve
# ---------------------------------------------------------------------------

def test_register_stores_qualified_name():
    reg = ToolRegistry()
    t = _make_tool("search_docs", "Search documentation.")
    reg.register(t, "rag")
    assert "rag:search_docs" in reg._tools
    assert "rag:search_docs" in reg._descriptors


def test_register_descriptor_fields():
    reg = ToolRegistry()
    t = _make_tool("find_x", "Find X in the system.")
    reg.register(t, "sys")
    desc = reg._descriptors["sys:find_x"]
    assert desc.qualified_name == "sys:find_x"
    assert desc.name == "find_x"
    assert desc.namespace == "sys"
    assert "Find X" in desc.description


def test_resolve_qualified_name_exact():
    reg = ToolRegistry()
    reg.register(_make_tool("alpha"), "ns")
    assert reg.resolve_qualified_name("ns:alpha") == "ns:alpha"


def test_resolve_qualified_name_raw_unambiguous():
    reg = ToolRegistry()
    reg.register(_make_tool("beta"), "ns")
    assert reg.resolve_qualified_name("beta") == "ns:beta"


def test_resolve_qualified_name_raw_ambiguous():
    reg = ToolRegistry()
    reg.register(_make_tool("dup"), "a")
    reg.register(_make_tool("dup"), "b")
    assert reg.resolve_qualified_name("dup") is None


def test_resolve_qualified_name_missing():
    reg = ToolRegistry()
    assert reg.resolve_qualified_name("unknown") is None


# ---------------------------------------------------------------------------
# ToolRegistry — search
# ---------------------------------------------------------------------------

def test_search_returns_match_on_name():
    reg = ToolRegistry()
    reg.register(_make_tool("file_reader", "Read files from disk."), "io")
    reg.register(_make_tool("send_email", "Send email via SMTP."), "mail")
    hits = reg.search("file", k=5)
    assert any(d.name == "file_reader" for d in hits)


def test_search_returns_match_on_description():
    reg = ToolRegistry()
    reg.register(_make_tool("obscure_tool", "Fetches invoice data from ERP."), "erp")
    hits = reg.search("invoice", k=5)
    assert any(d.name == "obscure_tool" for d in hits)


def test_search_no_match_returns_empty():
    reg = ToolRegistry()
    reg.register(_make_tool("alpha", "Does alpha things."), "ns")
    hits = reg.search("zzznomatch", k=5)
    assert hits == []


def test_search_respects_k():
    reg = ToolRegistry()
    for i in range(10):
        reg.register(_make_tool(f"data_tool_{i}", f"Data tool number {i}."), "data")
    hits = reg.search("data", k=3)
    assert len(hits) <= 3


# ---------------------------------------------------------------------------
# ToolRegistry — select / get
# ---------------------------------------------------------------------------

def test_select_by_qualified_name():
    reg = ToolRegistry()
    t = _make_tool("alpha")
    reg.register(t, "ns")
    result = reg.select(["ns:alpha"])
    assert result[0].name == "alpha"


def test_select_by_raw_name():
    reg = ToolRegistry()
    t = _make_tool("beta")
    reg.register(t, "ns")
    result = reg.select(["beta"])
    assert result[0].name == "beta"


def test_select_skips_ambiguous():
    reg = ToolRegistry()
    reg.register(_make_tool("dup"), "a")
    reg.register(_make_tool("dup"), "b")
    result = reg.select(["dup"])
    assert result == []


def test_get_returns_active_tools():
    reg = ToolRegistry()
    reg.register(_make_tool("gamma"), "ns")
    tools = reg.get(["ns:gamma"])
    assert len(tools) == 1
    assert tools[0].name == "gamma"


def test_get_skips_unknown_names():
    reg = ToolRegistry()
    reg.register(_make_tool("known"), "ns")
    tools = reg.get(["ns:known", "ns:unknown"])
    assert len(tools) == 1


# ---------------------------------------------------------------------------
# _merge_unique reducer
# ---------------------------------------------------------------------------

def test_merge_unique_appends_new():
    result = _merge_unique(["a:x"], ["a:y"])
    assert result == ["a:x", "a:y"]


def test_merge_unique_deduplicates():
    result = _merge_unique(["a:x", "a:y"], ["a:x", "a:z"])
    assert result.count("a:x") == 1
    assert "a:z" in result


def test_merge_unique_empty_new():
    result = _merge_unique(["a:x"], [])
    assert result == ["a:x"]


def test_merge_unique_rejects_non_string():
    result = _merge_unique(["a:x"], [123, "a:y"])  # type: ignore[list-item]
    assert 123 not in result
    assert "a:y" in result


# ---------------------------------------------------------------------------
# DynamicToolNode — dispatches activated tool
# ---------------------------------------------------------------------------

def test_dynamic_tool_node_calls_activated_tool():
    from langchain_core.messages import HumanMessage, AIMessage, ToolMessage
    from langchain_core.messages.tool import tool_call
    from agent.nodes import make_dynamic_tool_node

    reg = ToolRegistry()
    activated_tool = _make_tool("greet", "Greet someone.")
    reg.register(activated_tool, "demo")

    node = make_dynamic_tool_node(
        core_tools=[],
        meta_tools=[],
        registry=reg,
    )

    tc = tool_call(name="greet", args={"query": "hello"}, id="tc1")
    ai_msg = AIMessage(content="", tool_calls=[tc])
    state = {
        "messages": [HumanMessage(content="hi"), ai_msg],
        "active_tools": ["demo:greet"],
    }
    result = node(state, {"configurable": {}})
    assert any(isinstance(m, ToolMessage) for m in result["messages"])


def test_dynamic_tool_node_rejects_unactivated_tool():
    from langchain_core.messages import HumanMessage, AIMessage, ToolMessage
    from langchain_core.messages.tool import tool_call
    from agent.nodes import make_dynamic_tool_node

    reg = ToolRegistry()
    reg.register(_make_tool("secret", "Secret tool."), "demo")

    node = make_dynamic_tool_node(core_tools=[], meta_tools=[], registry=reg)

    tc = tool_call(name="secret", args={"query": "x"}, id="tc2")
    ai_msg = AIMessage(content="", tool_calls=[tc])
    state = {
        "messages": [HumanMessage(content="hi"), ai_msg],
        "active_tools": [],  # not activated — tool is known but not loaded
    }
    result = node(state, {"configurable": {}})
    # Should return an error ToolMessage rather than raising — lets conversation continue
    msgs = result["messages"]
    assert len(msgs) == 1
    assert isinstance(msgs[0], ToolMessage)
    assert msgs[0].status == "error"
    assert "not active" in msgs[0].content
