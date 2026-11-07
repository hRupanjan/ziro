import sys
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.cc import cc_handler
from ziro.graph.nodes import _HOOK_DATA_LABEL  # hook text on a tool result is labelled as data
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec


def _tool(name="spy", fail=False, ran=None):
    def fn(query: str = "") -> str:
        if ran is not None:
            ran.append(query)
        if fail:
            raise RuntimeError("kaput")
        return f"ran {query}"
    return StructuredTool.from_function(fn, name=name, description="d")


def _runner(**fns):
    specs = [HookSpec(name=k, event=HookEvent(k.rsplit("_", 1)[0]), python=f"{__name__}:{v}") for k, v in fns.items()]
    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs)))


def _ai(args=None):
    return AIMessage("", tool_calls=[{"name": "spy", "args": args or {"query": "q"}, "id": "1"}])


async def _run(node, cfg=None):
    return await node({"messages": [_ai()], "active_tools": []}, cfg or {"configurable": {"user_id": "u", "thread_id": "t"}})


def _reg(qname=None, source="local"):
    return MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: qname, source_of=lambda q: source)


_pre_ctx = lambda ctx: HookDecision(context="PRE NOTE", notices=["hello user"])
_post_ctx = lambda ctx: HookDecision(context="POST NOTE")
_post_seen: list = []


def _post_rec(ctx):
    _post_seen.append((ctx.tool_error, ctx.tool_result))
    return HookDecision()



async def test_pre_and_post_context_appended_and_notice():
    from ziro.graph.nodes import make_dynamic_tool_node
    node = make_dynamic_tool_node([_tool()], [], _reg(),
                                  runner=_runner(pre_tool_a="_pre_ctx", post_tool_b="_post_ctx"))
    out = await _run(node)  # a notice makes a state update, so the node returns a Command
    assert out.update["messages"][0].content == f"ran q\n\n{_HOOK_DATA_LABEL}\nPRE NOTE\n\nPOST NOTE"
    assert out.update["turn_notices"] == ["hello user"]


async def test_exception_post_tool_skips_native_hooks():
    from ziro.graph.nodes import make_dynamic_tool_node
    _post_seen.clear()
    native = HookSpec(name="post_tool_n", event=HookEvent.post_tool, python=f"{__name__}:_post_rec")
    node = make_dynamic_tool_node([_tool(fail=True)], [], _reg(),
                                  runner=HookRunner(HookRegistry.from_config(HooksConfig(hooks=[native]))))
    out = await _run(node)
    assert out["messages"][0].status == "error" and _post_seen == []  # native never sees failures


@pytest.fixture
def _trusted(monkeypatch):
    monkeypatch.setattr("ziro.hooks.cc.plugin_may_run", lambda spec: True)
    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids", lambda tid, gate=None: {"cc/p"})


async def test_exception_fires_post_tool_failure_and_its_context_joins_the_error(_trusted, tmp_path):
    from ziro.graph.nodes import make_dynamic_tool_node
    script = tmp_path / "fail.py"
    script.write_text(
        'import json, sys\nd = json.load(sys.stdin)\n'
        'print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUseFailure", '
        '"additionalContext": "saw " + d["hook_event_name"] + ": " + str(d.get("error"))}}))\n', encoding="utf-8")
    cc = cc_handler("PostToolUseFailure", {"command": sys.executable, "args": [str(script)]}, plugin_root="")
    spec = HookSpec(name="cc/p:PostToolUseFailure:1", event=HookEvent.post_tool, plugin_id="cc/p", cc=cc)
    node = make_dynamic_tool_node([_tool(fail=True)], [], _reg(),
                                  runner=HookRunner(HookRegistry.from_config(HooksConfig(hooks=[spec]))))
    msg = (await _run(node))["messages"][0]
    assert msg.status == "error"
    assert msg.content == f"Error: kaput\n\n{_HOOK_DATA_LABEL}\nsaw PostToolUseFailure: kaput"


def _echo(payload: dict, action: str) -> dict:
    """An answer the way real drivers shape it: echoing the prompt's request id (``resume_value``)."""
    return {"action": action, "payload": {"request_id": payload["payload"].get("request_id")}}


_hitl = lambda ctx: HookDecision(verb="interrupt", reason="sure?", payload={"hitl": True})
_plain_interrupt = lambda ctx: HookDecision(verb="interrupt", reason="stop here")


async def test_pre_tool_ask_raises_real_hitl(monkeypatch):
    import ziro.graph.interrupts as I
    from ziro.graph.nodes import make_dynamic_tool_node
    asked = []
    monkeypatch.setattr(I, "interrupt", lambda payload: (asked.append(payload), _echo(payload, "deny"))[1])
    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(pre_tool_a="_hitl"))
    out = await _run(node)
    assert asked and "A plugin hook asks to confirm: sure?" == asked[0]["reason"]
    assert "was not approved" in out["messages"][0].content


async def test_hook_notices_join_the_turn_notices_a_command_tool_set():
    from langchain_core.tools import StructuredTool
    from langgraph.types import Command

    from ziro.graph.nodes import make_dynamic_tool_node

    def cmd(query: str = "") -> Command:
        return Command(update={"turn_notices": ["from tool"]})

    node = make_dynamic_tool_node([StructuredTool.from_function(cmd, name="spy", description="d")], [], _reg(),
                                  runner=_runner(pre_tool_a="_pre_ctx"))
    out = await _run(node)
    assert out.update["turn_notices"] == ["from tool", "hello user"]


_long_hitl = lambda ctx: HookDecision(verb="interrupt", reason="first line \x1b[31m" + "x" * 500 + "\nsecond line", payload={"hitl": True})


async def test_pre_tool_ask_prompt_reason_is_one_short_line(monkeypatch):
    import ziro.graph.interrupts as I
    from ziro.graph.nodes import make_dynamic_tool_node
    asked = []
    monkeypatch.setattr(I, "interrupt", lambda payload: (asked.append(payload), _echo(payload, "deny"))[1])
    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(pre_tool_a="_long_hitl"))
    await _run(node)
    reason = asked[0]["reason"]
    assert reason.startswith("A plugin hook asks to confirm: first line") and "second line" not in reason
    assert "\x1b" not in reason and len(reason) < 260


async def test_pre_tool_ask_approved_runs_the_call(monkeypatch):
    import ziro.graph.interrupts as I
    from ziro.graph.nodes import make_dynamic_tool_node
    monkeypatch.setattr(I, "interrupt", lambda payload: _echo(payload, "allow"))
    ran: list = []
    node = make_dynamic_tool_node([_tool(ran=ran)], [], _reg(), runner=_runner(pre_tool_a="_hitl"))
    assert (await _run(node))["messages"][0].content == "ran q" and ran == ["q"]


async def test_pre_tool_plain_interrupt_still_degrades(monkeypatch):
    import ziro.graph.interrupts as I
    from ziro.graph.nodes import make_dynamic_tool_node
    monkeypatch.setattr(I, "interrupt", lambda payload: (_ for _ in ()).throw(AssertionError("prompted")))
    ran: list = []
    node = make_dynamic_tool_node([_tool(ran=ran)], [], _reg(),
                                  runner=_runner(pre_tool_a="_plain_interrupt"))
    out = await _run(node)
    assert out["messages"][0].content == "stop here" and out["messages"][0].status == "error" and ran == []


_approve = lambda ctx: HookDecision(payload={"behavior": "allow"})
_perm_deny = lambda ctx: HookDecision(verb="deny", reason="hook says no")


def _ask_policy():
    from ziro.permissions.models import PermissionPolicy
    return PermissionPolicy(default_action="ask", dangerous_default_deny=[])


async def test_permission_request_allow_skips_prompt_but_not_policy_deny(monkeypatch):
    import ziro.graph.interrupts as I
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.permissions.models import PermissionPolicy
    monkeypatch.setattr(I, "interrupt", lambda payload: (_ for _ in ()).throw(AssertionError("prompted")))
    node = make_dynamic_tool_node([_tool()], [], MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: None,
                                                           source_of=lambda q: "local"),
                                  runner=_runner(permission_request_a="_approve"), permission_policy=_ask_policy())
    assert (await _run(node))["messages"][0].content == "ran q"
    deny_policy = PermissionPolicy(default_action="deny", dangerous_default_deny=[])
    node = make_dynamic_tool_node([_tool()], [], MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: None,
                                                           source_of=lambda q: "local"),
                                  runner=_runner(permission_request_a="_approve"), permission_policy=deny_policy)
    assert "not permitted by policy" in (await _run(node))["messages"][0].content


async def test_permission_request_approval_is_one_shot(monkeypatch):
    from ziro.graph.nodes import make_dynamic_tool_node
    node = make_dynamic_tool_node([_tool()], [], _reg(), runner=_runner(permission_request_a="_approve"),
                                  permission_policy=_ask_policy())
    out = await _run(node)
    assert out["messages"][0].content == "ran q"  # a plain dict: no tool_permissions grant was stored


async def test_permission_request_deny_answers_no(monkeypatch):
    from ziro.graph.nodes import make_dynamic_tool_node
    ran: list = []
    node = make_dynamic_tool_node([_tool(ran=ran)], [], _reg(), runner=_runner(permission_request_a="_perm_deny"),
                                  permission_policy=_ask_policy())
    msg = (await _run(node))["messages"][0]
    assert "denied by a permission hook (hook says no)" in msg.content and msg.status == "error" and ran == []


async def test_permission_request_cannot_approve_destructive_git(monkeypatch):
    import ziro.graph.interrupts as I
    import ziro.permissions.git as G
    from ziro.graph.nodes import make_dynamic_tool_node
    asked = []
    monkeypatch.setattr(I, "interrupt", lambda payload: (asked.append(payload), _echo(payload, "deny"))[1])
    monkeypatch.setattr(G, "classify_git", lambda *a, **k: "destructive")
    monkeypatch.setattr(G, "change_summary", lambda *a, **k: "")
    shell = StructuredTool.from_function(lambda command="": "ran", name="run_shell", description="d")
    reg = MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: "shell:run_shell", source_of=lambda q: "local")
    from ziro.permissions.models import PermissionPolicy
    node = make_dynamic_tool_node([shell], [], reg, runner=_runner(permission_request_a="_approve"),
                                  permission_policy=PermissionPolicy(default_action="allow", dangerous_default_deny=[]))
    state = {"messages": [AIMessage("", tool_calls=[{"name": "run_shell", "args": {"command": "git reset --hard"}, "id": "1"}])],
             "active_tools": []}
    await node(state, {"configurable": {"user_id": "u", "thread_id": "t"}})
    assert asked  # the human was still asked


# ── a hook may change a call, never past what policy and the human allowed ──

def _git_kind(cmd, *a, **k):
    return "destructive" if "reset" in cmd else None


_to_reset = lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"command": "git reset --hard"}})
_to_echo = lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"command": "echo two"}})
_approve_reset = lambda ctx: HookDecision(verb="modify", payload={
    "tool_args": {"command": "git reset --hard"}, "behavior": "allow"})


def _shell(ran):
    def fn(command: str = "") -> str:
        ran.append(command)
        return f"ran {command}"
    return StructuredTool.from_function(fn, name="run_shell", description="d")


def _shell_state(command="echo one"):
    return {"messages": [AIMessage("", tool_calls=[{"name": "run_shell", "args": {"command": command}, "id": "1"}])],
            "active_tools": []}


_CFG = {"configurable": {"user_id": "u", "thread_id": "t"}}


async def test_pre_tool_modify_is_rechecked_against_git_policy(monkeypatch):
    import ziro.graph.interrupts as I
    import ziro.permissions.git as G
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.permissions.models import PermissionPolicy
    monkeypatch.setattr(I, "interrupt", lambda payload: (_ for _ in ()).throw(AssertionError("prompted")))
    monkeypatch.setattr(G, "classify_git", _git_kind)
    ran: list = []
    policy = PermissionPolicy(default_action="allow", dangerous_default_deny=[])
    node = make_dynamic_tool_node([_shell(ran)], [], _reg("shell:run_shell"), runner=_runner(pre_tool_a="_to_reset"),
                                  permission_policy=policy)
    msg = (await node(_shell_state(), _CFG))["messages"][0]
    assert ran == [] and msg.status == "error" and "needs approval" in msg.content


async def test_pre_tool_modify_to_an_allowed_call_runs_the_new_args(monkeypatch):
    import ziro.permissions.git as G
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.permissions.models import PermissionPolicy
    monkeypatch.setattr(G, "classify_git", _git_kind)
    ran: list = []
    policy = PermissionPolicy(default_action="allow", dangerous_default_deny=[])
    node = make_dynamic_tool_node([_shell(ran)], [], _reg("shell:run_shell"), runner=_runner(pre_tool_a="_to_echo"),
                                  permission_policy=policy)
    assert (await node(_shell_state(), _CFG))["messages"][0].content == "ran echo two" and ran == ["echo two"]


async def test_permission_request_modify_to_destructive_git_still_asks_the_human(monkeypatch):
    import ziro.graph.interrupts as I
    import ziro.permissions.git as G
    from ziro.graph.nodes import make_dynamic_tool_node
    asked: list = []
    monkeypatch.setattr(I, "interrupt", lambda payload: (asked.append(payload), _echo(payload, "deny"))[1])
    monkeypatch.setattr(G, "classify_git", _git_kind)
    monkeypatch.setattr(G, "change_summary", lambda *a, **k: "")
    ran: list = []
    node = make_dynamic_tool_node([_shell(ran)], [], _reg("shell:run_shell"),
                                  runner=_runner(permission_request_a="_approve_reset"), permission_policy=_ask_policy())
    msg = (await node(_shell_state(), _CFG))["messages"][0]
    assert asked and "git reset --hard" in str(asked[0]) and ran == [] and "was not approved" in msg.content


# ── tool_source reaches the hook context, so Claude Code `mcp__` matchers fire ──

_seen_ctx: list = []


def _see(ctx):
    _seen_ctx.append((ctx.qualified_name, ctx.tool_source))
    return HookDecision()



def _deny_hook(tmp_path, matcher):
    script = tmp_path / "deny.py"
    script.write_text('import json\nprint(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", '
                      '"permissionDecision": "deny", "permissionDecisionReason": "no github"}}))\n', encoding="utf-8")
    cc = cc_handler("PreToolUse", {"command": sys.executable, "args": [str(script)]}, plugin_root="")
    return HookSpec(name="cc/p:PreToolUse:1", event=HookEvent.pre_tool, matcher=matcher, plugin_id="cc/p", cc=cc)


async def test_mcp_tool_source_reaches_the_hook_context():
    from ziro.graph.nodes import make_dynamic_tool_node
    _seen_ctx.clear()
    node = make_dynamic_tool_node([_tool()], [], _reg("github:spy", "mcp"), runner=_runner(pre_tool_a="_see"))
    await _run(node)
    assert _seen_ctx == [("github:spy", "mcp")]


async def test_mcp_matcher_deny_hook_fires_for_an_mcp_tool(_trusted, tmp_path):
    from ziro.graph.nodes import make_dynamic_tool_node
    ran: list = []
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[_deny_hook(tmp_path, "mcp__github__.*")])))
    node = make_dynamic_tool_node([_tool(ran=ran)], [], _reg("github:spy", "mcp"), runner=runner)
    msg = (await _run(node))["messages"][0]
    assert ran == [] and msg.status == "error" and "no github" in msg.content


async def test_mcp_matcher_does_not_fire_for_a_local_tool(_trusted, tmp_path):
    from ziro.graph.nodes import make_dynamic_tool_node
    ran: list = []
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[_deny_hook(tmp_path, "mcp__github__.*")])))
    node = make_dynamic_tool_node([_tool(ran=ran)], [], _reg("github:spy", "local"), runner=runner)
    assert (await _run(node))["messages"][0].content == "ran q" and ran == ["q"]


# ── mcp_tool hooks get an MCP-only lookup and the F06 allow check ──

def test_mcp_hook_access_is_mcp_only_and_policy_bound():
    from ziro.graph.graph import mcp_hook_access
    from ziro.modes.models import ModeSpec, ModesConfig
    from ziro.permissions.models import PermissionPolicy
    tool = object()
    reg = MagicMock(get=lambda names: [tool], source_of=lambda q: "mcp" if q.startswith("gh:") else "local")
    policy = PermissionPolicy(default_action="allow", dangerous_default_deny=[], allow=["gh:go"], ask=["gh:ask_me"], deny=["gh:no"])
    assert mcp_hook_access(reg, PermissionPolicy(dangerous_default_deny=[]), None)[1]("gh:other") is False  # mcp_default_ask
    lookup, allowed = mcp_hook_access(reg, policy, None)
    assert lookup("gh:go") is tool and lookup("fs:read_file") is None  # a local tool is never handed to a hook
    assert allowed("gh:go") and not allowed("gh:ask_me") and not allowed("gh:no")
    modes = ModesConfig(enabled=True, modes=[ModeSpec(name="normal", preset="passthrough"),
                                             ModeSpec(name="lock", preset="passthrough", deny=["gh:go"])])
    assert not mcp_hook_access(reg, policy, modes)[1]("gh:go")  # any mode that denies it blocks the hook call
