"""Tests for ToolRegistry, meta-tools, DynamicToolNode, and state reducer."""

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from langchain_core.documents import Document
from langchain_core.tools import StructuredTool
from langgraph.store.memory import InMemoryStore

from ziro.graph.state import _merge_unique
from ziro.tools.registry import ToolDescriptor, ToolRegistry


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_tool(name: str, description: str = ""):
    def fn(query: str) -> str:
        return f"result from {name}"
    return StructuredTool.from_function(
        fn, name=name, description=description or f"Does {name} things."
    )


def test_args_summary_from_dict_args_schema_mcp_shape():
    """langchain_mcp_adapters sets args_schema to the raw JSON-schema *dict*
    (tool.inputSchema). _build_args_summary must read args off that dict, not
    collapse to '(no args)'."""
    from ziro.tools.registry import _build_args_summary

    class _PydModel:
        @staticmethod
        def model_json_schema():
            return {"properties": {}}  # empty pydantic input schema (MCP case)

    class _McpTool:
        name = "read_text_file"
        description = "Read a file as text."
        args_schema = {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "head": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                "tail": {"type": ["integer", "null"]},
            },
            "required": ["path"],
        }

        def get_input_schema(self):
            return _PydModel()

    summary = _build_args_summary(_McpTool())  # type: ignore[arg-type]
    assert "path: string" in summary
    assert "head?: integer" in summary   # optional via anyOf
    assert "tail?: integer" in summary   # optional via type list
    assert summary != "(no args)"


def test_args_summary_reads_pydantic_v1_input_schema():
    """get_input_schema() may hand back a pydantic v1 model, which exposes
    .schema() rather than .model_json_schema(). Reading it is the whole point of
    the v1 branch; this pins it so the duck-typing cannot regress to v2-only."""
    from ziro.tools.registry import _build_args_summary

    class _V1Model:
        """No model_json_schema attribute at all, exactly like pydantic v1."""

        @staticmethod
        def schema():
            return {
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            }

    class _V1Tool:
        name = "legacy_search"
        description = "Search, via a v1 schema."

        def get_input_schema(self):
            return _V1Model

    assert _build_args_summary(_V1Tool()) == "query: string"  # type: ignore[arg-type]


def test_args_summary_falls_back_when_get_input_schema_raises():
    """A surprising input-schema shape must cost us that one step, not the whole
    summary: the args_schema fallback still has to run. Regression guard for the
    raising type check that silently emptied every summary."""
    from ziro.tools.registry import _build_args_summary

    class _ExplodingTool:
        name = "exploding"
        description = "Its input schema blows up."
        args_schema = {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        }

        def get_input_schema(self):
            raise RuntimeError("input schema unavailable")

    assert _build_args_summary(_ExplodingTool()) == "path: string"  # type: ignore[arg-type]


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
    from ziro.graph.nodes import make_dynamic_tool_node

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
    result = asyncio.run(node(state, {"configurable": {}}))
    tool_msgs = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert tool_msgs
    # The persisted result is the tool's CLEAN output — not str(ToolMessage), which
    # (because ainvoke(tool_call) returns a ToolMessage) would bury it under a
    # `content='...'` repr that then reaches BOTH the model and the ⎿ TUI feed.
    assert tool_msgs[0].content == "result from greet"
    assert "content=" not in tool_msgs[0].content


def test_dynamic_tool_node_flattens_content_block_result():
    """A tool (e.g. MCP) whose ToolMessage content is a list of blocks is flattened
    to plain text, not persisted as a `[{'type':'text',...}]` repr."""
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.messages.tool import tool_call
    from langchain_core.tools import StructuredTool

    from ziro.graph.nodes import make_dynamic_tool_node

    def blocky(query: str) -> list:
        # A StructuredTool returning content blocks → ainvoke wraps it in a
        # ToolMessage(content=[...]); the node must flatten to the text.
        return [{"type": "text", "text": "hello"}, {"type": "text", "text": "world"}]

    reg = ToolRegistry()
    reg.register(StructuredTool.from_function(blocky, name="blocky", description="b"), "demo")
    node = make_dynamic_tool_node(core_tools=[], meta_tools=[], registry=reg)
    tc = tool_call(name="blocky", args={"query": "x"}, id="tc3")
    state = {"messages": [HumanMessage(content="hi"), AIMessage(content="", tool_calls=[tc])],
             "active_tools": ["demo:blocky"]}
    result = asyncio.run(node(state, {"configurable": {}}))
    tm = next(m for m in result["messages"] if isinstance(m, ToolMessage))
    assert tm.content == "hello\nworld" and "'type'" not in tm.content


def test_tool_content_text_helper():
    from ziro.graph.nodes import _tool_content_text

    assert _tool_content_text("plain") == "plain"
    assert _tool_content_text([{"type": "text", "text": "a"},
                               {"type": "text", "text": "b"}]) == "a\nb"
    assert _tool_content_text(["x", "y"]) == "x\ny"
    assert _tool_content_text(42) == "42"


def test_dynamic_tool_node_rejects_unactivated_tool():
    from langchain_core.messages import HumanMessage, AIMessage, ToolMessage
    from langchain_core.messages.tool import tool_call
    from ziro.graph.nodes import make_dynamic_tool_node

    reg = ToolRegistry()
    reg.register(_make_tool("secret", "Secret tool."), "demo")

    node = make_dynamic_tool_node(core_tools=[], meta_tools=[], registry=reg)

    tc = tool_call(name="secret", args={"query": "x"}, id="tc2")
    ai_msg = AIMessage(content="", tool_calls=[tc])
    state = {
        "messages": [HumanMessage(content="hi"), ai_msg],
        "active_tools": [],  # not activated — tool is known but not loaded
    }
    result = asyncio.run(node(state, {"configurable": {}}))
    # Should return an error ToolMessage rather than raising — lets conversation continue
    msgs = result["messages"]
    assert len(msgs) == 1
    assert isinstance(msgs[0], ToolMessage)
    assert msgs[0].status == "error"
    assert "not active" in msgs[0].content


def test_dynamic_tool_node_propagates_graph_interrupt():
    """A tool that calls interrupt() from inside its own body (F02/F07/F-ask
    pattern) must pause the whole graph, not have its GraphInterrupt swallowed
    into an error ToolMessage. GraphInterrupt < GraphBubbleUp < Exception, so a
    bare `except Exception` around tool.ainvoke(...) silently breaks every
    in-tool interrupt() call — this guards the `except GraphBubbleUp: raise` fix.

    interrupt() requires a real Pregel execution context (checkpointer-backed
    scratchpad), so this drives make_dynamic_tool_node through an actual
    compiled graph — calling the node function directly, outside a graph
    invocation, does not reproduce the bug this guards against. Uses the real
    AgentState schema (not a custom TypedDict): add_node infers the node's
    input schema from its `state: AgentState` type hint, so a differently
    shaped custom schema collides with AgentState's own channel definitions
    (e.g. active_tools' ReplaceActiveTools reducer) as soon as both are
    registered against the same StateGraph.
    """
    from langchain_core.messages import HumanMessage, AIMessage
    from langchain_core.messages.tool import tool_call
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, StateGraph
    from langgraph.types import interrupt
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.graph.state import AgentState

    def _pausing_fn(query: str) -> str:
        interrupt({"reason": "needs clarification"})
        return "unreachable"

    pausing_tool = StructuredTool.from_function(
        _pausing_fn, name="pause_me", description="Pauses via interrupt()."
    )
    reg = ToolRegistry()
    reg.register(pausing_tool, "demo")
    node = make_dynamic_tool_node(core_tools=[], meta_tools=[], registry=reg)

    builder = StateGraph(AgentState)
    builder.add_node("tools", node)
    builder.set_entry_point("tools")
    builder.add_edge("tools", END)
    graph = builder.compile(checkpointer=InMemorySaver())

    tc = tool_call(name="pause_me", args={"query": "x"}, id="tc3")
    ai_msg = AIMessage(content="", tool_calls=[tc])
    config = {"configurable": {"thread_id": "interrupt-guard", "user_id": "tester"}}
    result = asyncio.run(
        graph.ainvoke(
            {
                "messages": [HumanMessage(content="hi"), ai_msg],
                "active_tools": ["demo:pause_me"],
                "guardrail_blocked": False,
                "guardrail_reason": "",
                "guardrail_category": "",
            },
            config=config,
        )
    )
    # Before the fix: the bare `except Exception` swallowed GraphInterrupt into
    # an error ToolMessage — no __interrupt__ surfaced. After the fix: the
    # graph genuinely pauses.
    assert result.get("__interrupt__"), (
        "GraphInterrupt must propagate and pause the graph, not be swallowed "
        "into an error ToolMessage"
    )


# ---------------------------------------------------------------------------
# Phase 2 — index_descriptions + semantic search
# ---------------------------------------------------------------------------

def test_index_descriptions_builds_correct_documents():
    """index_descriptions() passes Documents with correct content/metadata to indexer."""
    reg = ToolRegistry()
    reg.register(_make_tool("fetch_data", "Fetch data from remote API."), "api")
    reg.register(_make_tool("send_alert", "Send an alert notification."), "notify")

    captured: list[Document] = []

    def fake_index(docs, collection="docs"):
        captured.extend(docs)
        return len(docs)

    # patch index_raw_documents where it's imported inside the method
    with patch("ziro.rag.retriever._CACHE", {}):
        with patch("ziro.rag.indexer.index_raw_documents", side_effect=fake_index) as mock_idx:
            reg.index_descriptions(collection="tools")

    assert mock_idx.called
    call_docs = mock_idx.call_args[0][0]
    qnames = {doc.metadata["qualified_name"] for doc in call_docs}
    assert "api:fetch_data" in qnames
    assert "notify:send_alert" in qnames

    for doc in call_docs:
        assert doc.metadata["qualified_name"] in ("api:fetch_data", "notify:send_alert")
        assert "name" in doc.metadata
        assert "namespace" in doc.metadata
        assert "args_summary" in doc.metadata
        # page_content is "<name>: <description>"
        assert ":" in doc.page_content


def test_index_descriptions_invalidates_retriever_cache():
    """index_descriptions() removes stale 'tools' entry from retriever cache."""
    reg = ToolRegistry()
    reg.register(_make_tool("alpha", "Alpha tool."), "ns")

    fake_cache: dict = {"tools": None}  # stale None entry

    with patch("ziro.rag.indexer.index_raw_documents", return_value=1):
        with patch("ziro.rag.retriever._CACHE", fake_cache):
            reg.index_descriptions(collection="tools")

    assert "tools" not in fake_cache


def test_search_uses_semantic_when_vectorstore_available():
    """search() returns results from the vectorstore when it's loaded."""
    reg = ToolRegistry()
    reg.register(_make_tool("weather_api", "Get current weather for a location."), "web")
    reg.register(_make_tool("send_email", "Send an email message."), "mail")

    # Mock vectorstore returning a weather_api hit
    mock_doc = Document(
        page_content="weather_api: Get current weather for a location.",
        metadata={"qualified_name": "web:weather_api", "name": "weather_api",
                  "namespace": "web", "args_summary": "query: string"},
    )
    mock_vs = MagicMock()
    mock_vs.similarity_search.return_value = [mock_doc]

    with patch("ziro.rag.retriever._load_vectorstore", return_value=mock_vs):
        hits = reg.search("weather forecast", k=3)

    assert len(hits) == 1
    assert hits[0].qualified_name == "web:weather_api"
    # search() over-fetches (k*3) then filters by the allow predicate before slicing to k.
    mock_vs.similarity_search.assert_called_once_with("weather forecast", k=9)


def test_search_pins_exact_tool_name_ahead_of_semantic_hits():
    # Live eval: search_tools("read_subagent") returned web_fetch. A query that is
    # a tool's name (raw or qualified) must return that tool first.
    reg = ToolRegistry()
    reg.register(_make_tool("read_subagent", "Read a running child's status."), "subagent")
    reg.register(_make_tool("web_fetch", "Fetch a web page."), "webfetch")
    wrong = Document(page_content="web_fetch", metadata={"qualified_name": "webfetch:web_fetch"})
    mock_vs = MagicMock()
    mock_vs.similarity_search.return_value = [wrong]

    with patch("ziro.rag.retriever._load_vectorstore", return_value=mock_vs):
        raw = reg.search("read_subagent", k=3)
        qualified = reg.search("subagent:read_subagent", k=3)

    assert [h.qualified_name for h in raw] == ["subagent:read_subagent", "webfetch:web_fetch"]
    assert qualified[0].qualified_name == "subagent:read_subagent"


def test_search_falls_back_to_keyword_when_vectorstore_unavailable():
    """search() falls back to keyword scoring when vectorstore is None."""
    reg = ToolRegistry()
    reg.register(_make_tool("invoice_tool", "Fetch invoice data from ERP."), "erp")

    with patch("ziro.rag.retriever._load_vectorstore", return_value=None):
        hits = reg.search("invoice", k=5)

    assert any(d.name == "invoice_tool" for d in hits)


def test_search_falls_back_to_keyword_when_vectorstore_returns_unknown_names():
    """search() falls back to keyword if vectorstore metadata has no known qualified_name."""
    reg = ToolRegistry()
    reg.register(_make_tool("known_tool", "Does known things."), "ns")

    stale_doc = Document(
        page_content="old_tool: Old description.",
        metadata={"qualified_name": "ns:old_tool"},  # not in registry
    )
    mock_vs = MagicMock()
    mock_vs.similarity_search.return_value = [stale_doc]

    with patch("ziro.rag.retriever._load_vectorstore", return_value=mock_vs):
        hits = reg.search("known", k=5)

    # Fell back to keyword; finds known_tool by name match
    assert any(d.name == "known_tool" for d in hits)


def test_search_respects_k_with_vectorstore():
    """search() passes k to vectorstore similarity_search."""
    reg = ToolRegistry()
    reg.register(_make_tool("t1", "Tool one."), "ns")

    mock_vs = MagicMock()
    mock_vs.similarity_search.return_value = []

    with patch("ziro.rag.retriever._load_vectorstore", return_value=mock_vs):
        reg.search("anything", k=7)

    # over-fetch factor of 3 (see ToolRegistry.search)
    mock_vs.similarity_search.assert_called_once_with("anything", k=21)


# ---------------------------------------------------------------------------
# Phase 4 — ReplaceActiveTools reducer support
# ---------------------------------------------------------------------------

def test_merge_unique_handles_replace():
    from ziro.graph.state import ReplaceActiveTools
    old = ["a:x", "a:y"]
    new = ReplaceActiveTools(["a:z"])
    result = _merge_unique(old, new)
    assert result == ["a:z"]


def test_merge_unique_replace_filters_non_strings():
    from ziro.graph.state import ReplaceActiveTools
    result = _merge_unique(["a:x"], ReplaceActiveTools(["a:y", 99, "a:z"]))  # type: ignore[list-item]
    assert 99 not in result
    assert "a:y" in result and "a:z" in result


def test_merge_unique_replace_empty_clears_list():
    from ziro.graph.state import ReplaceActiveTools
    result = _merge_unique(["a:x", "a:y"], ReplaceActiveTools([]))
    assert result == []


# ---------------------------------------------------------------------------
# Phase 4 — list_tools
# ---------------------------------------------------------------------------

def test_list_tools_returns_all_namespaces():
    from ziro.tools.meta_tools import make_meta_tools
    reg = ToolRegistry()
    reg.register(_make_tool("alpha", "Alpha desc."), "ns1")
    reg.register(_make_tool("beta", "Beta desc."), "ns2")
    meta = make_meta_tools(reg)
    list_t = next(t for t in meta if t.name == "list_tools")
    result = list_t.invoke({"namespace": ""})
    assert "ns1" in result
    assert "ns2" in result
    assert "ns1:alpha" in result
    assert "ns2:beta" in result


def test_list_tools_filters_by_namespace():
    from ziro.tools.meta_tools import make_meta_tools
    reg = ToolRegistry()
    reg.register(_make_tool("alpha", "Alpha desc."), "ns1")
    reg.register(_make_tool("beta", "Beta desc."), "ns2")
    meta = make_meta_tools(reg)
    list_t = next(t for t in meta if t.name == "list_tools")
    result = list_t.invoke({"namespace": "ns1"})
    assert "ns1:alpha" in result
    assert "ns2:beta" not in result


def test_list_tools_unknown_namespace_returns_hint():
    from ziro.tools.meta_tools import make_meta_tools
    reg = ToolRegistry()
    reg.register(_make_tool("alpha", "Alpha."), "ns1")
    meta = make_meta_tools(reg)
    list_t = next(t for t in meta if t.name == "list_tools")
    result = list_t.invoke({"namespace": "nonexistent"})
    assert "nonexistent" in result


def test_list_tools_empty_registry_returns_hint():
    from ziro.tools.meta_tools import make_meta_tools
    reg = ToolRegistry()
    meta = make_meta_tools(reg)
    list_t = next(t for t in meta if t.name == "list_tools")
    result = list_t.invoke({"namespace": ""})
    assert "No tools" in result


# ---------------------------------------------------------------------------
# Phase 4 — unload_tools
# ---------------------------------------------------------------------------

def _tc(tool, args: dict, tc_id: str, state: dict):
    """Invoke a tool that uses InjectedToolCallId/InjectedState via ToolCall format."""
    return tool.invoke({
        "type": "tool_call",
        "name": tool.name,
        "id": tc_id,
        "args": {**args, "state": state},
    })


def test_unload_tools_removes_from_active():
    from langgraph.types import Command
    from ziro.tools.meta_tools import make_meta_tools
    from ziro.graph.state import ReplaceActiveTools

    reg = ToolRegistry()
    reg.register(_make_tool("alpha", "Alpha."), "ns")
    reg.register(_make_tool("beta", "Beta."), "ns")
    meta = make_meta_tools(reg)
    unload_t = next(t for t in meta if t.name == "unload_tools")

    state = {"active_tools": ["ns:alpha", "ns:beta"], "messages": []}
    cmd = _tc(unload_t, {"names": ["ns:alpha"]}, "tc1", state)

    assert isinstance(cmd, Command)
    replace = cmd.update["active_tools"]
    assert isinstance(replace, ReplaceActiveTools)
    assert "ns:alpha" not in replace.tools
    assert "ns:beta" in replace.tools


def test_unload_tools_not_active_is_skipped():
    from langgraph.types import Command
    from ziro.tools.meta_tools import make_meta_tools
    from ziro.graph.state import ReplaceActiveTools

    reg = ToolRegistry()
    reg.register(_make_tool("alpha", "Alpha."), "ns")
    meta = make_meta_tools(reg)
    unload_t = next(t for t in meta if t.name == "unload_tools")

    state = {"active_tools": ["ns:alpha"], "messages": []}
    cmd = _tc(unload_t, {"names": ["ns:gamma"]}, "tc2", state)

    assert isinstance(cmd, Command)
    replace = cmd.update["active_tools"]
    assert isinstance(replace, ReplaceActiveTools)
    assert replace.tools == ["ns:alpha"]  # unchanged
    assert "skipped" in cmd.update["messages"][0].content


def test_unload_tools_reducer_applies():
    from ziro.graph.state import ReplaceActiveTools
    old = ["ns:alpha", "ns:beta"]
    replace = ReplaceActiveTools(["ns:beta"])
    result = _merge_unique(old, replace)
    assert result == ["ns:beta"]
    assert "ns:alpha" not in result


# ---------------------------------------------------------------------------
# Phase 4 — denylist enforcement
# ---------------------------------------------------------------------------

def test_load_tools_denylist_blocks_activation():
    from langgraph.types import Command
    from ziro.tools.meta_tools import make_meta_tools

    reg = ToolRegistry()
    reg.register(_make_tool("dangerous", "Dangerous tool."), "ns")
    meta = make_meta_tools(reg, denylist=["ns:dangerous"])
    load_t = next(t for t in meta if t.name == "load_tools")

    state = {"active_tools": [], "messages": []}
    cmd = _tc(load_t, {"names": ["ns:dangerous"]}, "tc3", state)

    assert isinstance(cmd, Command)
    assert cmd.update["active_tools"] == []
    assert "Blocked" in cmd.update["messages"][0].content


def test_load_tools_denylist_allows_non_denied():
    from langgraph.types import Command
    from ziro.tools.meta_tools import make_meta_tools

    reg = ToolRegistry()
    reg.register(_make_tool("safe", "Safe tool."), "ns")
    reg.register(_make_tool("dangerous", "Dangerous tool."), "ns")
    meta = make_meta_tools(reg, denylist=["ns:dangerous"])
    load_t = next(t for t in meta if t.name == "load_tools")

    state = {"active_tools": [], "messages": []}
    cmd = _tc(load_t, {"names": ["ns:safe", "ns:dangerous"]}, "tc4", state)

    assert isinstance(cmd, Command)
    assert "ns:safe" in cmd.update["active_tools"]
    assert "ns:dangerous" not in cmd.update["active_tools"]


# ---------------------------------------------------------------------------
# Phase 4 — max_active LRU eviction
# ---------------------------------------------------------------------------

def test_load_tools_evicts_oldest_when_max_active_exceeded():
    from langgraph.types import Command
    from ziro.tools.meta_tools import make_meta_tools
    from ziro.graph.state import ReplaceActiveTools

    reg = ToolRegistry()
    for i in range(5):
        reg.register(_make_tool(f"tool{i}", f"Tool {i}."), "ns")

    meta = make_meta_tools(reg, max_active=3)
    load_t = next(t for t in meta if t.name == "load_tools")

    # Pre-load 2 tools; load 2 more → combined=4 > max_active=3 → evict 1 oldest
    state = {"active_tools": ["ns:tool0", "ns:tool1"], "messages": []}
    cmd = _tc(load_t, {"names": ["ns:tool2", "ns:tool3"]}, "tc5", state)

    assert isinstance(cmd, Command)
    replace = cmd.update["active_tools"]
    assert isinstance(replace, ReplaceActiveTools)
    assert len(replace.tools) == 3
    assert "ns:tool0" not in replace.tools  # oldest evicted
    assert "Evicted" in cmd.update["messages"][0].content


def test_load_tools_no_eviction_within_max_active():
    from langgraph.types import Command
    from ziro.tools.meta_tools import make_meta_tools
    from ziro.graph.state import ReplaceActiveTools

    reg = ToolRegistry()
    for i in range(3):
        reg.register(_make_tool(f"tool{i}", f"Tool {i}."), "ns")

    meta = make_meta_tools(reg, max_active=5)
    load_t = next(t for t in meta if t.name == "load_tools")

    state = {"active_tools": ["ns:tool0"], "messages": []}
    cmd = _tc(load_t, {"names": ["ns:tool1", "ns:tool2"]}, "tc6", state)

    assert isinstance(cmd, Command)
    # Normal union path — active_tools is a plain list, not ReplaceActiveTools
    assert not isinstance(cmd.update["active_tools"], ReplaceActiveTools)
    assert "ns:tool1" in cmd.update["active_tools"]
    assert "ns:tool2" in cmd.update["active_tools"]


def test_load_tools_idempotent_already_active():
    from langgraph.types import Command
    from ziro.tools.meta_tools import make_meta_tools

    reg = ToolRegistry()
    reg.register(_make_tool("alpha", "Alpha."), "ns")
    meta = make_meta_tools(reg)
    load_t = next(t for t in meta if t.name == "load_tools")

    state = {"active_tools": ["ns:alpha"], "messages": []}
    cmd = _tc(load_t, {"names": ["ns:alpha"]}, "tc7", state)

    assert isinstance(cmd, Command)
    # Already active — valid list is empty, no eviction needed
    assert cmd.update["active_tools"] == []
    # Must NOT return "No names provided." — tells LLM the tool is callable
    ack = cmd.update["messages"][0].content
    assert "Already active" in ack, f"Expected 'Already active' in ack, got: {ack!r}"
    assert "No names provided" not in ack


# ---------------------------------------------------------------------------
# Defect 1 regression — load_tools dispatched through dynamic_tool_node
# ---------------------------------------------------------------------------

def test_dynamic_tool_node_load_tools_activates():
    """load_tools must activate via dynamic_tool_node (was broken: ValueError on InjectedState)."""
    from langchain_core.messages import AIMessage
    from langchain_core.messages.tool import tool_call
    from langgraph.types import Command
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tools.meta_tools import make_meta_tools

    reg = ToolRegistry()
    reg.register(_make_tool("my_tool", "A test tool."), "test_ns")

    meta = make_meta_tools(reg)
    node = make_dynamic_tool_node([], meta, reg)

    tc = tool_call(name="load_tools", args={"names": ["test_ns:my_tool"]}, id="tc_load1")
    ai_msg = AIMessage(content="", tool_calls=[tc])
    state = {"messages": [ai_msg], "active_tools": []}
    config = {"configurable": {"user_id": "test"}}

    result = asyncio.run(node(state, config))

    assert isinstance(result, Command), f"Expected Command, got {type(result)}"
    assert "test_ns:my_tool" in result.update.get("active_tools", [])


def test_dynamic_tool_node_unknown_plus_known_answers_both():
    """Mixed unknown+known calls: error for unknown, normal dispatch for known."""
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.messages.tool import tool_call
    from langgraph.types import Command
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tools.meta_tools import make_meta_tools

    reg = ToolRegistry()
    reg.register(_make_tool("my_tool", "A test tool."), "test_ns")

    meta = make_meta_tools(reg)
    node = make_dynamic_tool_node([], meta, reg)

    tc_unknown = tool_call(name="ghost_tool", args={}, id="tc_unknown")
    tc_known = tool_call(name="load_tools", args={"names": ["test_ns:my_tool"]}, id="tc_known")
    ai_msg = AIMessage(content="", tool_calls=[tc_unknown, tc_known])
    state = {"messages": [ai_msg], "active_tools": []}
    config = {"configurable": {"user_id": "test"}}

    result = asyncio.run(node(state, config))

    # load_tools returns Command; error and ack must both appear in messages
    assert isinstance(result, Command)
    msgs = result.update.get("messages", [])
    tool_msg_ids = {m.tool_call_id for m in msgs if isinstance(m, ToolMessage)}
    assert "tc_unknown" in tool_msg_ids, "unknown call must get a ToolMessage"
    assert "tc_known" in tool_msg_ids, "known call (load_tools ack) must get a ToolMessage"
    assert "test_ns:my_tool" in result.update.get("active_tools", [])


# ---------------------------------------------------------------------------
# Defect 2 + integration — active_tools through compiled graph + checkpointer
# ---------------------------------------------------------------------------

async def _run_active_tools_integration(db_path):
    from langchain_core.messages import AIMessage
    from langchain_core.messages.tool import tool_call
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    from langgraph.graph import END, StateGraph
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.graph.state import AgentState
    from ziro.tools.meta_tools import make_meta_tools

    reg = ToolRegistry()
    reg.register(_make_tool("my_tool", "My test tool."), "test_ns")
    for i in range(3):
        reg.register(_make_tool(f"extra_{i}", f"Extra tool {i}."), "extra")

    meta = make_meta_tools(reg, max_active=2)
    dtn = make_dynamic_tool_node([], meta, reg)

    builder = StateGraph(AgentState)
    builder.add_node("tools", dtn)
    builder.set_entry_point("tools")
    builder.add_edge("tools", END)

    async with AsyncSqliteSaver.from_conn_string(str(db_path)) as cp:
        graph = builder.compile(checkpointer=cp)
        thread = {"configurable": {"thread_id": "integ-thread", "user_id": "tester"}}

        # Turn 1: activate test_ns:my_tool — was crashing with TypeError (ReplaceActiveTools not serializable)
        tc1 = tool_call(name="load_tools", args={"names": ["test_ns:my_tool"]}, id="t1")
        out1 = await graph.ainvoke(
            {"messages": [AIMessage(content="", tool_calls=[tc1])],
             "active_tools": [], "guardrail_blocked": False,
             "guardrail_reason": "", "guardrail_category": ""},
            thread,
        )
        assert "test_ns:my_tool" in out1["active_tools"], out1["active_tools"]

        # Turn 2: add extra_0 + extra_1 — combined=3 > max_active=2 → LRU eviction
        tc2 = tool_call(name="load_tools", args={"names": ["extra:extra_0", "extra:extra_1"]}, id="t2")
        out2 = await graph.ainvoke(
            {"messages": [AIMessage(content="", tool_calls=[tc2])]},
            thread,
        )
        assert "extra:extra_0" in out2["active_tools"], out2["active_tools"]
        assert "extra:extra_1" in out2["active_tools"], out2["active_tools"]
        assert "test_ns:my_tool" not in out2["active_tools"], "oldest must be evicted"

        # Turn 3: unload extra_0 — was crashing with TypeError before @dataclass fix
        tc3 = tool_call(name="unload_tools", args={"names": ["extra:extra_0"]}, id="t3")
        out3 = await graph.ainvoke(
            {"messages": [AIMessage(content="", tool_calls=[tc3])]},
            thread,
        )
        assert "extra:extra_0" not in out3["active_tools"], out3["active_tools"]
        assert "extra:extra_1" in out3["active_tools"], out3["active_tools"]

        # Turn 4: resume same thread — active_tools must be restored from checkpoint
        tc4 = tool_call(name="unload_tools", args={"names": ["extra:extra_1"]}, id="t4")
        out4 = await graph.ainvoke(
            {"messages": [AIMessage(content="", tool_calls=[tc4])]},
            thread,
        )
        assert out4["active_tools"] == [], out4["active_tools"]


def test_active_tools_integration_with_checkpointer(tmp_path):
    """End-to-end: activation, LRU eviction, unload, and thread resume through AsyncSqliteSaver."""
    import asyncio
    asyncio.run(_run_active_tools_integration(tmp_path / "integ.db"))


# ---------------------------------------------------------------------------
# MCP integration — ingest_mcp_tools → registry → search_tools → load_tools
# ---------------------------------------------------------------------------

def test_ingest_mcp_tools_registers_under_server_namespace():
    from ziro.tools.bootstrap import ingest_mcp_tools

    reg = ToolRegistry()
    mcp_tool = _make_tool("read_file")
    ingest_mcp_tools(reg, {"filesystem": [mcp_tool]})

    assert "filesystem:read_file" in reg._tools
    assert reg._descriptors["filesystem:read_file"].source == "mcp"
    assert reg._descriptors["filesystem:read_file"].namespace == "filesystem"


def test_ingest_mcp_tools_multiple_servers():
    from ziro.tools.bootstrap import ingest_mcp_tools

    reg = ToolRegistry()
    ingest_mcp_tools(reg, {
        "filesystem": [_make_tool("read_file"), _make_tool("list_dir")],
        "github": [_make_tool("search_repositories")],
    })

    assert "filesystem:read_file" in reg._tools
    assert "filesystem:list_dir" in reg._tools
    assert "github:search_repositories" in reg._tools


def test_ingest_mcp_tools_empty_list_skipped():
    from ziro.tools.bootstrap import ingest_mcp_tools

    reg = ToolRegistry()
    ingest_mcp_tools(reg, {"filesystem": []})
    assert len(reg._tools) == 0


def test_ingest_mcp_tools_source_is_mcp():
    from ziro.tools.bootstrap import ingest_mcp_tools

    reg = ToolRegistry()
    ingest_mcp_tools(reg, {"srv": [_make_tool("alpha")]})
    assert reg._descriptors["srv:alpha"].source == "mcp"


def test_mcp_tool_discoverable_via_search_tools():
    from ziro.tools.bootstrap import ingest_mcp_tools
    from ziro.tools.meta_tools import make_meta_tools

    reg = ToolRegistry()
    ingest_mcp_tools(reg, {"filesystem": [_make_tool("read_file", "Read a file from disk.")]})
    meta = make_meta_tools(reg)
    search_t = next(t for t in meta if t.name == "search_tools")

    result = search_t.invoke({"query": "file"})
    assert "filesystem:read_file" in result


def test_mcp_tool_activatable_via_load_tools():
    from langgraph.types import Command
    from ziro.tools.bootstrap import ingest_mcp_tools
    from ziro.tools.meta_tools import make_meta_tools

    reg = ToolRegistry()
    ingest_mcp_tools(reg, {"filesystem": [_make_tool("read_file", "Read a file from disk.")]})
    meta = make_meta_tools(reg)
    load_t = next(t for t in meta if t.name == "load_tools")

    state = {"active_tools": [], "messages": []}
    cmd = _tc(load_t, {"names": ["filesystem:read_file"]}, "tc_mcp1", state)

    assert isinstance(cmd, Command)
    assert "filesystem:read_file" in cmd.update["active_tools"]


def test_mcp_tool_dispatched_by_dynamic_tool_node():
    """DynamicToolNode can call an MCP tool once activated."""
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.messages.tool import tool_call
    from ziro.tools.bootstrap import ingest_mcp_tools
    from ziro.tools.meta_tools import make_meta_tools
    from ziro.graph.nodes import make_dynamic_tool_node

    reg = ToolRegistry()
    ingest_mcp_tools(reg, {"filesystem": [_make_tool("read_file", "Read a file.")]})
    meta = make_meta_tools(reg)
    node = make_dynamic_tool_node([], meta, reg)

    tc = tool_call(name="read_file", args={"query": "README.md"}, id="tc_mcp2")
    ai_msg = AIMessage(content="", tool_calls=[tc])
    state = {
        "messages": [ai_msg],
        "active_tools": ["filesystem:read_file"],
    }
    result = asyncio.run(node(state, {"configurable": {}}))
    msgs = result["messages"] if isinstance(result, dict) else result.update.get("messages", [])
    assert any(isinstance(m, ToolMessage) and m.tool_call_id == "tc_mcp2" for m in msgs)


def test_mcp_tool_dispatched_by_dynamic_tool_node_with_qualified_name():
    """DynamicToolNode accepts qualified active tool names shown by search_tools/load_tools."""
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.messages.tool import tool_call
    from ziro.tools.bootstrap import ingest_mcp_tools
    from ziro.tools.meta_tools import make_meta_tools
    from ziro.graph.nodes import make_dynamic_tool_node

    reg = ToolRegistry()
    ingest_mcp_tools(reg, {"filesystem": [_make_tool("list_allowed_directories", "List allowed dirs.")]})
    meta = make_meta_tools(reg)
    node = make_dynamic_tool_node([], meta, reg)

    tc = tool_call(name="filesystem:list_allowed_directories", args={"query": ""}, id="tc_mcp_qn")
    ai_msg = AIMessage(content="", tool_calls=[tc])
    state = {
        "messages": [ai_msg],
        "active_tools": ["filesystem:list_allowed_directories"],
    }
    result = asyncio.run(node(state, {"configurable": {}}))
    msgs = result["messages"] if isinstance(result, dict) else result.update.get("messages", [])
    assert any(isinstance(m, ToolMessage) and m.tool_call_id == "tc_mcp_qn" for m in msgs)
    assert not any(isinstance(m, ToolMessage) and m.status == "error" for m in msgs)


def test_mcp_tool_not_bound_before_activation():
    """MCP tool registered in registry but NOT in active_tools → DynamicToolNode returns error."""
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.messages.tool import tool_call
    from ziro.tools.bootstrap import ingest_mcp_tools
    from ziro.tools.meta_tools import make_meta_tools
    from ziro.graph.nodes import make_dynamic_tool_node

    reg = ToolRegistry()
    ingest_mcp_tools(reg, {"filesystem": [_make_tool("read_file", "Read a file.")]})
    meta = make_meta_tools(reg)
    node = make_dynamic_tool_node([], meta, reg)

    tc = tool_call(name="read_file", args={"query": "README.md"}, id="tc_mcp3")
    ai_msg = AIMessage(content="", tool_calls=[tc])
    state = {
        "messages": [ai_msg],
        "active_tools": [],  # not activated
    }
    result = asyncio.run(node(state, {"configurable": {}}))
    msgs = result["messages"] if isinstance(result, dict) else result.update.get("messages", [])
    error_msgs = [m for m in msgs if isinstance(m, ToolMessage) and m.status == "error"]
    assert error_msgs, "Expected error ToolMessage for unactivated MCP tool"
    assert "not active" in error_msgs[0].content


def test_mcp_tool_search_then_load_pipeline():
    """Full search→load pipeline: search_tools finds MCP tool, load_tools activates it."""
    from langgraph.types import Command
    from ziro.tools.bootstrap import ingest_mcp_tools
    from ziro.tools.meta_tools import make_meta_tools

    reg = ToolRegistry()
    ingest_mcp_tools(reg, {
        "filesystem": [
            _make_tool("read_file", "Read contents of a file from disk."),
            _make_tool("list_dir", "List directory contents."),
        ]
    })
    meta = make_meta_tools(reg)
    search_t = next(t for t in meta if t.name == "search_tools")
    load_t = next(t for t in meta if t.name == "load_tools")

    # Step 1: discover
    search_result = search_t.invoke({"query": "read file"})
    assert "filesystem:read_file" in search_result

    # Step 2: activate
    state = {"active_tools": [], "messages": []}
    cmd = _tc(load_t, {"names": ["filesystem:read_file"]}, "tc_pipe1", state)

    assert isinstance(cmd, Command)
    assert "filesystem:read_file" in cmd.update["active_tools"]
    assert "filesystem:list_dir" not in cmd.update["active_tools"]


def test_spawn_tools_bring_read_and_kill_along():
    """spawn/dispatch replies tell the agent to call read_subagent / kill_subagent
    on the handle; a live run hit "Tool 'kill_subagent' is not active" doing so."""
    from ziro.tools.meta_tools import make_meta_tools

    reg = ToolRegistry()
    for name in ("spawn_subagent", "read_subagent", "kill_subagent"):
        reg.register(_make_tool(name, f"{name}."), "subagent")

    assert reg.expand(["subagent:spawn_subagent"]) == [
        "subagent:spawn_subagent", "subagent:read_subagent", "subagent:kill_subagent",
    ]

    load_t = next(t for t in make_meta_tools(reg, denylist=["subagent:kill_subagent"])
                  if t.name == "load_tools")
    cmd = _tc(load_t, {"names": ["spawn_subagent"]}, "tc9", {"active_tools": [], "messages": []})
    assert cmd.update["active_tools"] == ["subagent:spawn_subagent", "subagent:read_subagent"]
