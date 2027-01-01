"""Tests for the Tool Permission System (F06).

Layered like the plan's Testing section:
  * pure ``evaluate`` precedence + glob forms (offline, no I/O)
  * durable store round-trip (real SqliteStore, in-memory)
  * config / profile loaders (missing file → safe defaults)
  * node-level gate: allow dispatches, deny blocks, ask raises the F02 interrupt,
    allow-always persists, allow-this-thread persists, anti-bypass on the
    resolved qualified name, default-deny for dangerous tools.
"""

from __future__ import annotations

import asyncio

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import StructuredTool

from ziro.permissions.models import PermissionPolicy
from ziro.permissions.policy import evaluate


def _run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# evaluate() — pure precedence, offline
# ---------------------------------------------------------------------------

def test_disabled_always_allows():
    pol = PermissionPolicy(enabled=False, deny=["*:*"], dangerous_default_deny=["*:*"])
    d = evaluate(pol, "shell:rm", "local", set(), set())
    assert d.action == "allow"


def test_default_action_when_nothing_matches():
    pol = PermissionPolicy(default_action="ask", dangerous_default_deny=[])
    assert evaluate(pol, "rag:search", "local", set(), set()).action == "ask"
    pol2 = PermissionPolicy(default_action="allow", dangerous_default_deny=[])
    assert evaluate(pol2, "rag:search", "local", set(), set()).action == "allow"


def test_mcp_tool_defaults_to_ask():
    """R3: an MCP tool with no matching rule → ask, not the allow default."""
    pol = PermissionPolicy(default_action="allow", dangerous_default_deny=[])
    # local tool still follows default_action …
    assert evaluate(pol, "some:tool", "local", set(), set()).action == "allow"
    # … but the same-named tool from an MCP server is gated.
    assert evaluate(pol, "some:tool", "mcp", set(), set()).action == "ask"


def test_mcp_explicit_allow_opts_back_in():
    pol = PermissionPolicy(default_action="allow", allow=["trusted:*"], dangerous_default_deny=[])
    assert evaluate(pol, "trusted:read", "mcp", set(), set()).action == "allow"


def test_mcp_default_ask_can_be_disabled():
    pol = PermissionPolicy(default_action="allow", mcp_default_ask=False, dangerous_default_deny=[])
    assert evaluate(pol, "some:tool", "mcp", set(), set()).action == "allow"


def test_mcp_remembered_grant_still_short_circuits():
    pol = PermissionPolicy(default_action="allow", dangerous_default_deny=[])
    assert evaluate(pol, "some:tool", "mcp", {"some:tool"}, set()).action == "allow"


def test_deny_beats_ask_beats_allow():
    pol = PermissionPolicy(
        dangerous_default_deny=[],
        deny=["ns:tool"],
        ask=["ns:tool"],
        allow=["ns:tool"],
    )
    assert evaluate(pol, "ns:tool", "mcp", set(), set()).action == "deny"

    pol2 = PermissionPolicy(dangerous_default_deny=[], ask=["ns:tool"], allow=["ns:tool"])
    assert evaluate(pol2, "ns:tool", "mcp", set(), set()).action == "ask"

    pol3 = PermissionPolicy(dangerous_default_deny=[], allow=["ns:tool"])
    assert evaluate(pol3, "ns:tool", "mcp", set(), set()).action == "allow"


def test_dangerous_default_deny_without_explicit_allow():
    pol = PermissionPolicy()  # default dangerous_default_deny=["shell:*"]
    d = evaluate(pol, "shell:rm", "local", set(), set())
    assert d.action == "deny"


def test_explicit_allow_lifts_dangerous_default_deny():
    pol = PermissionPolicy(allow=["shell:ls"])
    assert evaluate(pol, "shell:ls", "local", set(), set()).action == "allow"
    # a sibling dangerous tool not in allow stays denied
    assert evaluate(pol, "shell:rm", "local", set(), set()).action == "deny"


def test_dangerous_default_deny_beats_remembered_grant():
    """A dangerous tool can never be allow-always'd by accident."""
    pol = PermissionPolicy()  # shell:* dangerous, not in allow
    d = evaluate(pol, "shell:rm", "local", thread_grants=set(), durable_grants={"shell:rm"})
    assert d.action == "deny"


def test_remembered_grants_short_circuit_ask():
    pol = PermissionPolicy(dangerous_default_deny=[], ask=["playwright:*"])
    # durable grant
    assert evaluate(pol, "playwright:click", "mcp", set(), {"playwright:click"}).action == "allow"
    # thread grant
    assert evaluate(pol, "playwright:click", "mcp", {"playwright:click"}, set()).action == "allow"
    # without a grant it asks
    assert evaluate(pol, "playwright:click", "mcp", set(), set()).action == "ask"


def test_glob_forms():
    pol = PermissionPolicy(
        dangerous_default_deny=[],
        ask=["ns:*", "*:browser_open", "ns2:tool_*", "*:*write*"],
    )
    assert evaluate(pol, "ns:anything", "mcp", set(), set()).action == "ask"        # ns:*
    assert evaluate(pol, "other:browser_open", "mcp", set(), set()).action == "ask"  # *:tool
    assert evaluate(pol, "ns2:tool_x", "mcp", set(), set()).action == "ask"          # ns:tool_*
    assert evaluate(pol, "files:safe_write_doc", "mcp", set(), set()).action == "ask"  # *:*write*


# ---------------------------------------------------------------------------
# durable store round-trip (real SqliteStore)
# ---------------------------------------------------------------------------

def _mem_store():
    from langgraph.store.memory import InMemoryStore

    return InMemoryStore()


def test_durable_grant_round_trip_and_idempotent():
    from ziro.permissions.store import load_durable_grants, save_durable_grant

    store = _mem_store()
    assert load_durable_grants(store, "u1", "researcher") == set()

    save_durable_grant(store, "u1", "researcher", "playwright:click")
    save_durable_grant(store, "u1", "researcher", "playwright:click")  # idempotent
    save_durable_grant(store, "u1", "researcher", "telegram:send")

    grants = load_durable_grants(store, "u1", "researcher")
    assert grants == {"playwright:click", "telegram:send"}

    # isolation by user + agent
    assert load_durable_grants(store, "u2", "researcher") == set()
    assert load_durable_grants(store, "u1", "default") == set()


# ---------------------------------------------------------------------------
# config / profile loaders
# ---------------------------------------------------------------------------

def test_load_permissions_policy_missing_is_default():
    from ziro.core.config import load_permissions_policy

    pol = load_permissions_policy("does/not/exist.yaml")
    assert isinstance(pol, PermissionPolicy)
    assert pol.enabled is True
    assert pol.default_action == "allow"
    assert pol.dangerous_default_deny == ["shell:*"]


def test_load_permissions_policy_reads_yaml(tmp_path):
    from ziro.core.config import load_permissions_policy

    p = tmp_path / "permissions.yaml"
    p.write_text(
        "version: '1'\nenabled: true\ndefault_action: ask\n"
        "deny:\n  - '*:*delete*'\nask:\n  - 'playwright:*'\nallow:\n  - 'rag:*'\n"
    )
    pol = load_permissions_policy(p)
    assert pol.default_action == "ask"
    assert "playwright:*" in pol.ask
    assert "rag:*" in pol.allow


def test_profile_load_permissions_missing_is_default(tmp_path):
    from ziro.core.agent_profiles import AgentProfile

    prof = AgentProfile(agent_id="x", name="X", description="", config_dir=tmp_path)
    pol = prof.load_permissions()
    assert isinstance(pol, PermissionPolicy)
    assert pol.enabled is True


def test_profile_load_permissions_reads_agent_file(tmp_path):
    from ziro.core.agent_profiles import AgentProfile

    (tmp_path / "permissions.yaml").write_text("enabled: true\nask:\n  - 'telegram:*'\n")
    prof = AgentProfile(agent_id="x", name="X", description="", config_dir=tmp_path)
    pol = prof.load_permissions()
    assert "telegram:*" in pol.ask


# ---------------------------------------------------------------------------
# write-glob must not gate internal planning (regression)
# ---------------------------------------------------------------------------

def test_file_write_ask_does_not_gate_internal_tasks():
    """A file-write ask rule must not also catch the internal ``tasks:write_todos``
    state tool — planning is not an external write and must never prompt."""
    pol = PermissionPolicy(
        default_action="allow", ask=["fs_write:*"], allow=["tasks:*"],
        dangerous_default_deny=[],
    )
    assert evaluate(pol, "tasks:write_todos", "local", set(), set()).action == "allow"
    assert evaluate(pol, "fs_write:write_file", "local", set(), set()).action == "ask"


def test_bundled_default_agent_does_not_gate_planning():
    """The shipped default agent used a blanket ``*:*write*`` ask glob that wrongly
    prompted on ``tasks:write_todos``. Guard the narrowed policy: planning stays
    silent while file writes (fs_write) and third-party MCP writes still ask."""
    from ziro.core.agent_profiles import AGENTS_DIR, _load_profile_dir

    pol = _load_profile_dir(AGENTS_DIR / "default").load_permissions()
    assert "*:*write*" not in pol.ask
    assert evaluate(pol, "tasks:write_todos", "local", set(), set()).action == "allow"
    assert evaluate(pol, "fs_write:write_file", "local", set(), set()).action == "ask"
    # MCP writes remain gated by mcp_default_ask, not the removed glob.
    assert evaluate(pol, "sharepoint:update_file", "mcp", set(), set()).action == "ask"


# ---------------------------------------------------------------------------
# AgentState field + reducer
# ---------------------------------------------------------------------------

def test_tool_permissions_reducer_unions():
    from ziro.graph.state import AgentState, _merge_unique

    assert "tool_permissions" in AgentState.__annotations__
    assert _merge_unique(["a:b"], ["a:b", "c:d"]) == ["a:b", "c:d"]


# ---------------------------------------------------------------------------
# Node integration — gate behavior
# ---------------------------------------------------------------------------

def _spy_tool(name, recorder):
    def fn(query: str = "", **kw) -> str:
        recorder["ran"] = True
        recorder["args"] = {"query": query}
        return f"ran {name}"
    return StructuredTool.from_function(fn, name=name, description=f"{name} tool")


class _Registry:
    """Minimal registry stand-in: maps qualified names to a single tool."""

    def __init__(self, qname, tool, source="mcp"):
        self._qname = qname
        self._tool = tool
        self._source = source

    def get(self, names):
        return [self._tool for n in names if n == self._qname]

    def resolve_qualified_name(self, name):
        if name == self._qname or name == self._tool.name or name == self._qname.replace(":", "_"):
            return self._qname
        return None

    def all_descriptors(self):
        return []

    def source_of(self, qname):
        return self._source if qname == self._qname else "local"


def _make_node(policy, registry, store=None):
    from ziro.graph.nodes import make_dynamic_tool_node

    return make_dynamic_tool_node(
        [], [], registry, permission_policy=policy, store=store
    )


def test_allow_dispatches_tool():
    rec = {}
    tool = _spy_tool("click", rec)
    reg = _Registry("playwright:click", tool)
    pol = PermissionPolicy(dangerous_default_deny=[], allow=["playwright:*"])
    node = _make_node(pol, reg)

    ai = AIMessage(content="", tool_calls=[{"name": "playwright:click", "args": {}, "id": "1"}])
    out = _run(node({"messages": [ai], "active_tools": ["playwright:click"]},
                    {"configurable": {"user_id": "u", "agent_id": "researcher"}}))
    msgs = out["messages"] if isinstance(out, dict) else out.update["messages"]
    assert rec.get("ran") is True
    assert isinstance(msgs[0], ToolMessage) and msgs[0].status != "error"


def test_deny_blocks_and_returns_error_toolmessage():
    rec = {}
    tool = _spy_tool("delete", rec)
    reg = _Registry("playwright:delete_all", tool)
    pol = PermissionPolicy(dangerous_default_deny=[], deny=["*:*delete*"])
    node = _make_node(pol, reg)

    ai = AIMessage(content="", tool_calls=[{"name": "playwright:delete_all", "args": {}, "id": "1"}])
    out = _run(node({"messages": [ai], "active_tools": ["playwright:delete_all"]},
                    {"configurable": {"user_id": "u", "agent_id": "researcher"}}))
    msgs = out["messages"] if isinstance(out, dict) else out.update["messages"]
    assert "ran" not in rec  # never dispatched
    assert isinstance(msgs[0], ToolMessage)
    assert msgs[0].status == "error"


def test_human_denial_tells_agent_not_to_retry_or_work_around(monkeypatch):
    # Harness evals caught agents re-sending a denied call or routing around it
    # through the shell. The denial result must say not to.
    import ziro.graph.interrupts as interrupts
    from ziro.graph.interrupts import InterruptResponse

    monkeypatch.setattr(
        interrupts, "request_permission",
        lambda *a, **k: InterruptResponse(action="deny", source="human"),
    )
    rec = {}
    tool = _spy_tool("click", rec)
    reg = _Registry("playwright:click", tool)
    pol = PermissionPolicy(dangerous_default_deny=[], ask=["playwright:*"])
    node = _make_node(pol, reg)

    ai = AIMessage(content="", tool_calls=[{"name": "playwright:click", "args": {}, "id": "1"}])
    out = _run(node({"messages": [ai], "active_tools": ["playwright:click"]},
                    {"configurable": {"user_id": "u", "agent_id": "researcher"}}))
    msgs = out["messages"] if isinstance(out, dict) else out.update["messages"]
    assert "ran" not in rec
    text = msgs[0].content
    assert msgs[0].status == "error" and "was not approved (deny)" in text
    assert "Do not retry" in text and "another way" in text


def test_default_deny_dangerous_tool_blocks():
    rec = {}
    tool = _spy_tool("rm", rec)
    reg = _Registry("shell:rm", tool, source="local")
    pol = PermissionPolicy()  # shell:* dangerous, no allow
    node = _make_node(pol, reg)

    ai = AIMessage(content="", tool_calls=[{"name": "shell:rm", "args": {}, "id": "1"}])
    out = _run(node({"messages": [ai], "active_tools": ["shell:rm"]},
                    {"configurable": {"user_id": "u", "agent_id": "researcher"}}))
    msgs = out["messages"] if isinstance(out, dict) else out.update["messages"]
    assert "ran" not in rec
    assert msgs[0].status == "error"


def test_anti_bypass_raw_underscore_qualified_same_verdict():
    """The same MCP tool called by raw / underscore / qualified name → same deny."""
    pol = PermissionPolicy(dangerous_default_deny=[], deny=["playwright:*"])
    for called in ("playwright:click", "playwright_click", "click"):
        rec = {}
        tool = _spy_tool("click", rec)
        reg = _Registry("playwright:click", tool)
        node = _make_node(pol, reg)
        ai = AIMessage(content="", tool_calls=[{"name": called, "args": {}, "id": "1"}])
        out = _run(node({"messages": [ai], "active_tools": ["playwright:click"]},
                        {"configurable": {"user_id": "u", "agent_id": "researcher"}}))
        msgs = out["messages"] if isinstance(out, dict) else out.update["messages"]
        assert msgs[0].status == "error", f"{called} should be denied"
        assert "ran" not in rec, f"{called} should not dispatch"


def test_thread_grant_short_circuits_ask():
    """A qname already in state['tool_permissions'] runs without re-prompting."""
    rec = {}
    tool = _spy_tool("click", rec)
    reg = _Registry("playwright:click", tool)
    pol = PermissionPolicy(dangerous_default_deny=[], ask=["playwright:*"])
    node = _make_node(pol, reg)

    ai = AIMessage(content="", tool_calls=[{"name": "playwright:click", "args": {}, "id": "1"}])
    out = _run(node({"messages": [ai], "active_tools": ["playwright:click"],
                     "tool_permissions": ["playwright:click"]},
                    {"configurable": {"user_id": "u", "agent_id": "researcher"}}))
    msgs = out["messages"] if isinstance(out, dict) else out.update["messages"]
    assert rec.get("ran") is True
    assert msgs[0].status != "error"


def test_durable_grant_short_circuits_ask():
    """A qname in the durable store runs without re-prompting (allow-always carry-over)."""
    from ziro.permissions.store import save_durable_grant

    rec = {}
    tool = _spy_tool("click", rec)
    reg = _Registry("playwright:click", tool)
    store = _mem_store()
    save_durable_grant(store, "u", "researcher", "playwright:click")
    pol = PermissionPolicy(dangerous_default_deny=[], ask=["playwright:*"])
    node = _make_node(pol, reg, store=store)

    ai = AIMessage(content="", tool_calls=[{"name": "playwright:click", "args": {}, "id": "1"}])
    out = _run(node({"messages": [ai], "active_tools": ["playwright:click"]},
                    {"configurable": {"user_id": "u", "agent_id": "researcher"}}))
    msgs = out["messages"] if isinstance(out, dict) else out.update["messages"]
    assert rec.get("ran") is True
    assert msgs[0].status != "error"


def test_answered_call_skipped_on_resume():
    """Idempotent across resume: a tool_call already answered by a ToolMessage is skipped."""
    rec = {}
    tool = _spy_tool("click", rec)
    reg = _Registry("playwright:click", tool)
    pol = PermissionPolicy(dangerous_default_deny=[], allow=["playwright:*"])
    node = _make_node(pol, reg)

    ai = AIMessage(content="", tool_calls=[{"name": "playwright:click", "args": {}, "id": "1"}])
    prior = ToolMessage("already done", tool_call_id="1")
    out = _run(node({"messages": [ai, prior], "active_tools": ["playwright:click"]},
                    {"configurable": {"user_id": "u", "agent_id": "researcher"}}))
    msgs = out["messages"] if isinstance(out, dict) else out.update["messages"]
    assert "ran" not in rec  # not double-dispatched
    assert msgs == []
