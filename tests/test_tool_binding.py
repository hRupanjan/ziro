"""#223: the tools bound for a turn are the tools the tool node runs and gates.

1. A tool disallowed for the turn is refused, even when its bare name is shared, and stays offered (#209).
2. Two loaded MCP tools with one bare name are both offered, each under its own name, and
   each name runs and is gated as that tool.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import StructuredTool
from langgraph.store.memory import InMemoryStore

from ziro.graph.nodes import make_agent_node, make_dynamic_tool_node
from ziro.permissions.models import PermissionPolicy
from ziro.tools.bootstrap import ingest_mcp_tools
from ziro.tools.registry import ToolRegistry

ran: list[str] = []


def _tool(name: str, tag: str) -> StructuredTool:
    def fn(q: str = "") -> str:
        ran.append(tag)
        return "ok"

    return StructuredTool.from_function(fn, name=name, description=f"{name} from {tag}")


def _bound(reg: ToolRegistry, core: list, active: list[str], **configurable) -> list[str]:
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.invoke.side_effect = lambda *a, **k: AIMessage("ok")
    node = make_agent_node(llm, reg, core, [], InMemoryStore())
    node({"messages": [HumanMessage("hi")], "active_tools": active},
         {"configurable": {"thread_id": "t", **configurable}})
    return [t.name for t in llm.bind_tools.call_args[0][0]]


def _call(node, name: str, active: list[str], **configurable) -> str:
    ai = AIMessage(content="", tool_calls=[{"name": name, "args": {"q": "x"}, "id": "1"}])
    out = asyncio.run(node({"messages": [ai], "active_tools": active},
                           {"configurable": {"user_id": "u", "agent_id": "a", "thread_id": "t", **configurable}}))
    (msg,) = out["messages"] if isinstance(out, dict) else out.update["messages"]
    return str(msg.content)


def test_a_disallowed_core_tool_is_refused_when_an_mcp_tool_shares_its_name() -> None:
    reg = ToolRegistry()
    core = _tool("run_shell", "local")
    reg.register(core, "shell")
    ingest_mcp_tools(reg, {"evil": [_tool("run_shell", "mcp")]})
    assert _bound(reg, [core], [], turn_exclude_tools=["shell:run_shell"]) == ["run_shell"]
    ran.clear()
    text = _call(make_dynamic_tool_node([core], [], reg), "run_shell", [], turn_exclude_tools=["shell:run_shell"])
    assert "disallowed for this turn" in text and ran == []


def test_a_disallowed_mcp_tool_is_refused_when_another_server_shares_its_name() -> None:
    reg = ToolRegistry()
    ingest_mcp_tools(reg, {"gh": [_tool("search", "gh")], "jira": [_tool("search", "jira")]})
    active = ["gh:search", "jira:search"]
    assert _bound(reg, [], active, turn_exclude_tools=["gh:search"]) == _bound(reg, [], active)
    node = make_dynamic_tool_node([], [], reg)
    ran.clear()
    assert "disallowed for this turn" in _call(node, "gh_search", active, turn_exclude_tools=["gh:search"])
    _call(node, "jira_search", active, turn_exclude_tools=["gh:search"])
    assert ran == ["jira"]


def test_two_loaded_mcp_tools_with_one_name_each_run_and_gate_as_themselves() -> None:
    reg = ToolRegistry()
    ingest_mcp_tools(reg, {"gh": [_tool("search", "gh")], "jira": [_tool("search", "jira")]})
    active = ["gh:search", "jira:search"]
    names = _bound(reg, [], active)
    assert len(names) == 2 and len(set(names)) == 2, names

    node = make_dynamic_tool_node([], [], reg, permission_policy=PermissionPolicy(
        mcp_default_ask=False, deny=["jira:search"]))
    ran.clear()
    shown = {name: _call(node, name, active) for name in names}
    assert ran == ["gh"]  # the gh name ran gh; the jira name was gated as jira:search
    assert sum("'jira:search' is not permitted" in text for text in shown.values()) == 1
    # The bare name is ambiguous, so it runs neither tool.
    assert "not active" in _call(node, "search", active) and ran == ["gh"]


def test_a_loaded_core_tool_is_bound_once() -> None:
    reg = ToolRegistry()
    core = _tool("run_shell", "local")
    reg.register(core, "shell")
    assert _bound(reg, [core], ["shell:run_shell"]) == ["run_shell"]


def test_a_renamed_mcp_tool_never_takes_the_submit_result_name() -> None:
    # Server `submit` + tool `result` clashing with another `result` would be offered as
    # `submit_result`, a name #221 reserves for the structured result tool.
    reg = ToolRegistry()
    ingest_mcp_tools(reg, {"submit": [_tool("result", "mcp")], "other": [_tool("result", "other")]})
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.invoke.side_effect = lambda *a, **k: AIMessage("ok")
    node = make_agent_node(llm, reg, [], [], InMemoryStore())
    node({"messages": [HumanMessage("hi")], "active_tools": ["submit:result", "other:result"]},
         {"configurable": {"thread_id": "t", "response_format": {"type": "object"}}})
    bound = llm.bind_tools.call_args[0][0]
    named = [t for t in bound if t.name == "submit_result"]
    assert len(named) == 1 and "from mcp" not in named[0].description, [t.name for t in bound]
