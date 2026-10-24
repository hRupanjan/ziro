"""An ``lsp:*`` call is the stricter of its own verdict and ``fs:read_file``'s (every mode, every caller)."""

import asyncio

import pytest
from langchain_core.messages import AIMessage

from tests.test_permissions import _Registry, _spy_tool
from ziro.modes.models import ModeSpec
from ziro.permissions.mode import apply_mode
from ziro.permissions.models import PermissionPolicy
from ziro.subagents.ceiling import DEFAULT_MUTATING_GLOBS

_TOOLS = ("lsp:definition", "lsp:references", "lsp:hover", "lsp:document_symbols", "lsp:workspace_symbols",
          "lsp:implementation", "lsp:call_hierarchy")
_MODES = [ModeSpec(name="normal", preset="passthrough"), ModeSpec(name="plan", preset="readonly"),
          ModeSpec(name="ask", preset="confirm"), ModeSpec(name="auto", preset="auto")]


def _act(policy, q, mode, grants=(), durable=()):
    return apply_mode(policy, mode, q, "local", set(grants), set(durable), DEFAULT_MUTATING_GLOBS).action


@pytest.mark.parametrize("deny", [["fs:*"], ["fs:read_file"]])
@pytest.mark.parametrize("mode", _MODES, ids=lambda m: m.name)
def test_denied_file_reads_deny_every_lsp_tool(deny, mode):
    policy = PermissionPolicy(deny=deny)
    for q in _TOOLS:
        assert _act(policy, q, mode) == "deny", q


@pytest.mark.parametrize("mode", _MODES, ids=lambda m: m.name)
def test_an_explicit_lsp_allow_never_beats_a_read_deny(mode):
    policy = PermissionPolicy(allow=["lsp:*"], deny=["fs:read_file"])
    assert all(_act(policy, q, mode) == "deny" for q in _TOOLS)
    # a durable grant on the lsp tool does not lift a deny either
    assert _act(policy, "lsp:hover", mode, durable={"lsp:hover"}) == "deny"


def test_asked_file_reads_ask_for_lsp_too():
    policy = PermissionPolicy(ask=["fs:read_file"])
    by_mode = {m.name: _act(policy, "lsp:references", m) for m in _MODES}
    # `auto` is the no-confirmation mode: it lifts every ask, as it does for read_file itself
    assert by_mode == {"normal": "ask", "plan": "ask", "ask": "ask", "auto": "allow"}
    assert {m.name: _act(policy, "fs:read_file", m) for m in _MODES} == by_mode
    # the user approving this very tool is honoured; approving some other tool is not
    assert _act(policy, "lsp:references", _MODES[0], grants={"lsp:references"}) == "allow"
    assert _act(policy, "lsp:references", _MODES[0], durable={"lsp:hover"}) == "ask"


def test_the_lsp_namespace_own_rules_still_apply():
    assert _act(PermissionPolicy(deny=["lsp:*"]), "lsp:hover", _MODES[0]) == "deny"
    assert _act(PermissionPolicy(deny=["lsp:*"]), "fs:read_file", _MODES[0]) == "allow"
    assert _act(PermissionPolicy(ask=["lsp:hover"]), "lsp:hover", _MODES[0]) == "ask"
    assert _act(PermissionPolicy(ask=["lsp:hover"]), "lsp:definition", _MODES[0]) == "allow"
    # a mode that denies the namespace itself
    assert apply_mode(PermissionPolicy(), ModeSpec(name="m", preset="passthrough", deny=["lsp:*"]), "lsp:hover",
                      "local", set(), set(), DEFAULT_MUTATING_GLOBS).action == "deny"


@pytest.mark.parametrize("policy", [PermissionPolicy(), PermissionPolicy(default_action="ask"),
                                    PermissionPolicy(default_action="deny"), PermissionPolicy(enabled=False),
                                    PermissionPolicy(deny=["fs_write:*", "shell:*"])])
@pytest.mark.parametrize("mode", _MODES, ids=lambda m: m.name)
def test_default_fs_rules_leave_the_verdict_unchanged(policy, mode):
    """With no rule touching ``fs:read_file`` the verdict equals the bare lsp verdict, so nothing else moves."""
    from ziro.permissions.mode import _apply_mode

    for q in _TOOLS:
        assert _act(policy, q, mode) == _apply_mode(policy, mode, q, "local", set(), set(),
                                                    DEFAULT_MUTATING_GLOBS).action
    if not policy.enabled:
        assert _act(policy, "lsp:hover", mode) == "allow"


def test_other_tools_are_untouched_by_the_rule():
    policy = PermissionPolicy(deny=["fs:read_file"])
    assert _act(policy, "web_search:web_search", _MODES[0]) == "allow"
    assert _act(policy, "fs_write:write_file", _MODES[0]) == "allow"


def _drive(policy, mode_cfg=None):
    from ziro.graph.nodes import make_dynamic_tool_node

    rec: dict = {}
    reg = _Registry("lsp:hover", _spy_tool("hover", rec), source="local")
    node = make_dynamic_tool_node([], [], reg, permission_policy=policy, modes_config=mode_cfg)
    ai = AIMessage(content="", tool_calls=[{"name": "lsp:hover", "args": {}, "id": "1"}])
    out = asyncio.run(node({"messages": [ai], "active_tools": ["lsp:hover"]},
                           {"configurable": {"user_id": "u", "agent_id": "a", "thread_id": "t1"}}))
    msgs = out["messages"] if isinstance(out, dict) else out.update["messages"]
    return rec, msgs


def test_the_tool_node_refuses_an_lsp_call_when_reads_are_denied():
    rec, msgs = _drive(PermissionPolicy(deny=["fs:*"]))
    assert "ran" not in rec and msgs[0].status == "error"
    rec, msgs = _drive(PermissionPolicy())
    assert rec.get("ran") is True


def test_a_subagent_evaluates_its_own_policy():
    """The child's own policy decides: one that denies reads loses the tools, one that does not keeps them,
    whatever the parent's rules were."""
    child_denied = PermissionPolicy(deny=["fs:read_file"])
    child_open = PermissionPolicy()
    sub = ModeSpec(name="normal", preset="passthrough")      # resolve_spec gives a child no overlay
    assert _act(child_denied, "lsp:hover", sub) == "deny"
    assert _act(child_open, "lsp:hover", sub) == "allow"


def test_an_ask_on_file_reads_reaches_the_shared_hitl_seam_and_a_headless_deny_stops_the_call(monkeypatch):
    """`ask` on read_file makes the lsp call raise the same F02 interrupt; a headless driver answers `deny`
    (no human), so an unattended run never reaches the server. An approval runs the tool."""
    import ziro.graph.interrupts as interrupts
    from ziro.graph.interrupts import InterruptResponse

    asked: list = []

    def answer(action):
        def fake(tool_name, args, **kw):
            asked.append(tool_name)
            return InterruptResponse(action=action, source="human")
        return fake

    monkeypatch.setattr(interrupts, "request_permission", answer("deny"))
    rec, msgs = _drive(PermissionPolicy(ask=["fs:read_file"]))
    assert asked == ["lsp:hover"] and "ran" not in rec and msgs[0].status == "error"
    monkeypatch.setattr(interrupts, "request_permission", answer("allow"))
    rec, msgs = _drive(PermissionPolicy(ask=["fs:read_file"]))
    assert rec.get("ran") is True
