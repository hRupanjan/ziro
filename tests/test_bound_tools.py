"""#229: a tool keeps the name it is offered under when another tool loads, a call under an old bare
name still runs (gated as the qualified tool), and a lookup that fits several tools says so."""

from __future__ import annotations

import asyncio

from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

from ziro.graph.nodes import bound_tools, make_dynamic_tool_node
from ziro.permissions.models import PermissionPolicy
from ziro.tools.bootstrap import ingest_mcp_tools
from ziro.tools.meta_tools import make_meta_tools
from ziro.tools.registry import ToolRegistry

ran: list[str] = []


def _registry(*qualified: str) -> ToolRegistry:
    reg = ToolRegistry()
    for qname in qualified:
        namespace, _, name = qname.rpartition(":")

        def fn(q: str = "", tag: str = qname) -> str:
            ran.append(tag)
            return "ok"

        ingest_mcp_tools(reg, {namespace: [StructuredTool.from_function(fn, name=name, description=f"{name} tool")]})
    return reg


def _names(reg: ToolRegistry, *active: str) -> dict[str, str]:
    """Qualified name -> offered name of the active tools."""
    return {q or "": name for name, (q, _) in bound_tools(reg, [], [], {}, list(active)).items()}


def _call(reg: ToolRegistry, name: str, *active: str, policy: PermissionPolicy | None = None, **configurable) -> str:
    ran.clear()
    node = make_dynamic_tool_node([], [], reg, permission_policy=policy)
    ai = AIMessage(content="", tool_calls=[{"name": name, "args": {"q": "x"}, "id": "1"}])
    out = asyncio.run(node({"messages": [ai], "active_tools": list(active)},
                           {"configurable": {"user_id": "u", "agent_id": "a", "thread_id": "t", **configurable}}))
    (msg,) = out["messages"] if isinstance(out, dict) else out.update["messages"]
    return str(msg.content)


def _meta(reg: ToolRegistry, tool: str, active: list[str] | None = None, denylist: list[str] | None = None, **args) -> str:
    metas = {t.name: t for t in make_meta_tools(reg, denylist=denylist)}
    if tool == "search_tools":
        return str(metas[tool].invoke(args))
    out = metas[tool].invoke({"type": "tool_call", "name": tool, "id": "1",
                              "args": {**args, "state": {"active_tools": active or []}}})
    return str(out.update["messages"][0].content)


def test_name_stable_when_clashing_tool_loads() -> None:
    reg = _registry("crm:lookup", "erp:lookup")
    alone = _names(reg, "crm:lookup")
    both = _names(reg, "erp:lookup", "crm:lookup")
    assert alone["crm:lookup"] == both["crm:lookup"] == "crm_lookup"
    assert both["erp:lookup"] == "erp_lookup"


def test_unique_tool_keeps_bare_name() -> None:
    assert _names(_registry("crm:lookup", "erp:other"), "crm:lookup") == {"crm:lookup": "lookup"}


def test_alias_collision_keeps_both() -> None:
    reg = _registry("a_b:c", "a:b_c", "x:b_c", "x:c")
    both = _names(reg, "a_b:c", "a:b_c")
    assert both == {"a:b_c": "a_b_c", "a_b:c": "a_b_c_2"}
    assert _names(reg, "a_b:c") == {"a_b:c": "a_b_c_2"}
    assert _names(reg, "a:b_c") == {"a:b_c": "a_b_c"}


def test_alias_never_takes_a_unique_bare_name() -> None:
    reg = _registry("a:b", "c:b", "z:a_b")
    assert _names(reg, "a:b", "z:a_b") == {"a:b": "a_b_2", "z:a_b": "a_b"}


def test_name_of_an_unloaded_tool_never_reaches_another() -> None:
    reg = _registry("a_b:c", "a:b_c", "x:b_c", "x:c")
    assert "not active" in _call(reg, "a_b_c", "a_b:c") and ran == []
    _call(reg, "a_b_c_2", "a_b:c")
    assert ran == ["a_b:c"]


def test_call_under_old_bare_name_still_resolves() -> None:
    _call(_registry("crm:lookup", "erp:lookup"), "lookup", "crm:lookup")
    assert ran == ["crm:lookup"]


def test_old_bare_name_gated_on_qualified_name() -> None:
    reg = _registry("crm:lookup", "erp:lookup")
    denied = PermissionPolicy(mcp_default_ask=False, deny=["crm:*"])
    assert "'crm:lookup' is not permitted" in _call(reg, "lookup", "crm:lookup", policy=denied)
    assert ran == []
    _call(reg, "lookup", "erp:lookup", policy=denied)
    assert ran == ["erp:lookup"]


def test_old_bare_name_is_excluded_for_the_turn_by_qualified_name() -> None:
    text = _call(_registry("crm:lookup", "erp:lookup"), "lookup", "crm:lookup", turn_exclude_tools=["crm:lookup"])
    assert "disallowed for this turn" in text and ran == []


def test_old_bare_name_with_two_active_tools_refused() -> None:
    text = _call(_registry("crm:lookup", "erp:lookup"), "lookup", "crm:lookup", "erp:lookup")
    assert "not active" in text and ran == []


def test_old_name_of_inactive_tool_refused() -> None:
    reg = _registry("crm:lookup", "erp:lookup")
    assert "not active" in _call(reg, "lookup") and ran == []
    assert "not active" in _call(reg, "crm_lookup", "erp:lookup") and ran == []


AMBIGUOUS = "Ambiguous (use a qualified name): lookup -> crm:lookup, erp:lookup"


def test_load_tools_reports_ambiguous() -> None:
    text = _meta(_registry("crm:lookup", "erp:lookup"), "load_tools", names=["lookup", "nope"])
    assert AMBIGUOUS in text
    assert "Not found (check name with search_tools): nope" in text


def test_search_tools_reports_ambiguous() -> None:
    reg = _registry("crm:lookup", "erp:lookup")
    assert AMBIGUOUS in _meta(reg, "search_tools", query="lookup")
    assert "Ambiguous" not in _meta(reg, "search_tools", query="crm:lookup")


def test_unload_tools_reports_ambiguous() -> None:
    text = _meta(_registry("crm:lookup", "erp:lookup"), "unload_tools", active=["crm:lookup"], names=["lookup"])
    assert AMBIGUOUS in text and "Not active" not in text


def test_ambiguous_omits_denied_tools() -> None:
    reg = _registry("crm:lookup", "erp:lookup", "hr:lookup")
    for tool, args in (("load_tools", {"names": ["lookup"]}), ("unload_tools", {"names": ["lookup"]}),
                       ("search_tools", {"query": "lookup"})):
        line = next(ln for ln in _meta(reg, tool, denylist=["hr:lookup"], **args).splitlines() if "Ambiguous" in ln)
        assert AMBIGUOUS in line and "hr:lookup" not in line, tool
    everything = ["crm:lookup", "erp:lookup", "hr:lookup"]
    assert _meta(reg, "load_tools", denylist=everything, names=["lookup"]) == "Blocked by policy: lookup"


def test_matches_finds_a_plugin_tool_by_bare_name() -> None:
    reg = _registry("plug:srv:search", "gh:find")
    assert reg.matches("search") == ["plug:srv:search"]
    assert reg.matches("srv:search") == ["plug:srv:search"]  # resolved before, still does
    assert reg.matches("gh:find") == ["gh:find"]
    assert reg.matches("nope") == []
    assert reg.resolve_qualified_name("search") == "plug:srv:search"
