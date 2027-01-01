"""Tests for the hooks framework (app/hooks/) and its graph-node wiring.

Covers: models/config parsing, registry ordering + matcher filtering, runner
short-circuit/fold semantics + no-op fast path, Python/shell callables, per-agent
config resolution, and node integration (pre_tool deny/modify, post_tool modify,
post_turn once-per-turn, no-op regression).
"""

from __future__ import annotations

import asyncio
import shlex
import sys
import textwrap
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool

from ziro.hooks import (
    HookContext,
    HookDecision,
    HookEvent,
    HookOutcome,
    HookRegistry,
    HookRunner,
)
from ziro.hooks.models import HookSpec, HooksConfig, TOOL_EVENTS


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ctx(event=HookEvent.pre_tool, tool_name=None, tool_args=None, tool_result=None):
    return HookContext(
        event=event,
        state={},
        config={"user_id": "u", "agent_id": "a", "thread_id": "t"},
        tool_name=tool_name,
        tool_args=tool_args,
        tool_result=tool_result,
    )


def _spec(name, event=HookEvent.pre_tool, **kw):
    return HookSpec(name=name, event=event, **kw)


# ---------------------------------------------------------------------------
# Models / config
# ---------------------------------------------------------------------------

def test_hooks_config_defaults_empty_and_enabled():
    cfg = HooksConfig()
    assert cfg.enabled is True
    assert cfg.hooks == []


def test_hooks_config_parses_full_yaml():
    data = {
        "version": "1",
        "enabled": True,
        "hooks": [
            {"name": "perm", "event": "pre_tool", "matcher": "*",
             "python": "pkg.mod:fn"},
            {"name": "audit", "event": "post_tool", "matcher": "shell:*",
             "shell": "echo hi", "on_error": "deny"},
        ],
    }
    cfg = HooksConfig(**data)
    assert len(cfg.hooks) == 2
    assert cfg.hooks[0].event == HookEvent.pre_tool
    assert cfg.hooks[1].on_error == "deny"


def test_tool_events_set():
    assert HookEvent.pre_tool in TOOL_EVENTS
    assert HookEvent.post_tool in TOOL_EVENTS
    assert HookEvent.post_turn not in TOOL_EVENTS


def test_hook_decision_allow_classmethod():
    d = HookDecision.allow()
    assert d.verb == "allow"


def test_hook_context_apply_merges_tool_args():
    ctx = _ctx(tool_name="t", tool_args={"a": 1, "b": 2})
    d = HookDecision(verb="modify", payload={"tool_args": {"b": 9, "c": 3}})
    new = ctx.apply(d)
    assert new.tool_args == {"a": 1, "b": 9, "c": 3}
    # original untouched
    assert ctx.tool_args == {"a": 1, "b": 2}


def test_hook_context_apply_sets_tool_result():
    ctx = _ctx(event=HookEvent.post_tool, tool_name="t", tool_result="orig")
    d = HookDecision(verb="modify", payload={"tool_result": "new"})
    new = ctx.apply(d)
    assert new.tool_result == "new"


# ---------------------------------------------------------------------------
# load_hooks_config
# ---------------------------------------------------------------------------

def test_load_hooks_config_missing_file_returns_default(tmp_path):
    from ziro.core.config import load_hooks_config

    cfg = load_hooks_config(tmp_path / "nope.yaml")
    assert isinstance(cfg, HooksConfig)
    assert cfg.hooks == []
    assert cfg.enabled is True


def test_load_hooks_config_reads_file(tmp_path):
    from ziro.core.config import load_hooks_config

    p = tmp_path / "hooks.yaml"
    p.write_text(textwrap.dedent("""
        version: "1"
        enabled: true
        hooks:
          - name: h1
            event: pre_tool
            python: pkg.mod:fn
    """))
    cfg = load_hooks_config(p)
    assert len(cfg.hooks) == 1
    assert cfg.hooks[0].name == "h1"


# ---------------------------------------------------------------------------
# Registry: ordering, matcher, fast path
# ---------------------------------------------------------------------------

def test_registry_disabled_config_is_empty():
    cfg = HooksConfig(enabled=False, hooks=[_spec("h1")])
    reg = HookRegistry.from_config(cfg)
    assert reg.is_empty()
    assert reg.for_event(HookEvent.pre_tool) == []


def test_registry_skips_disabled_hooks():
    cfg = HooksConfig(hooks=[_spec("on"), _spec("off", enabled=False)])
    reg = HookRegistry.from_config(cfg)
    hooks = reg.for_event(HookEvent.pre_tool, "anytool")
    assert [h.spec.name for h in hooks] == ["on"]


def test_registry_for_event_missing_is_fast_path():
    reg = HookRegistry.from_config(HooksConfig(hooks=[_spec("h", event=HookEvent.pre_tool)]))
    assert reg.for_event(HookEvent.post_turn) == []


def test_registry_orders_by_config_then_name():
    cfg = HooksConfig(hooks=[
        _spec("zebra"),
        _spec("apple"),
    ])
    reg = HookRegistry.from_config(cfg)
    names = [h.spec.name for h in reg.for_event(HookEvent.pre_tool, "anytool")]
    # config-declaration order preserved (zebra before apple)
    assert names == ["zebra", "apple"]


def test_registry_tool_matcher_filters_by_glob():
    cfg = HooksConfig(hooks=[_spec("sh", matcher="shell:*")])
    reg = HookRegistry.from_config(cfg)
    assert [h.spec.name for h in reg.for_event(HookEvent.pre_tool, "shell:run")] == ["sh"]
    assert reg.for_event(HookEvent.pre_tool, "search_rag") == []


def _tool_ctx(called: str, qualified: str, bare: str) -> HookContext:
    return HookContext(event=HookEvent.pre_tool, state={}, config={}, tool_name=called,
                       qualified_name=qualified, bare_name=bare)


def _fires(matcher: str, ctx: HookContext) -> bool:
    return bool(HookRegistry.from_config(HooksConfig(hooks=[_spec("h", matcher=matcher)])).matching(ctx.event, ctx))


def test_hooks_yaml_namespace_matcher_fires():
    ctx = _tool_ctx("search", "gh:search", "search")
    assert _fires("gh:*", ctx)
    assert not _fires("jira:*", ctx)


def test_hooks_yaml_bare_matcher_still_fires():
    ctx = _tool_ctx("run_shell", "shell:run_shell", "run_shell")
    assert _fires("run_shell", ctx) and _fires("*run_shell", ctx)


def test_bare_deny_matcher_fires_on_aliased_tool():
    """#229: a tool offered as gh_search is still the `search` a deny hook names, end to end."""
    from ziro.graph.nodes import make_dynamic_tool_node
    from ziro.tools.bootstrap import ingest_mcp_tools
    from ziro.tools.registry import ToolRegistry

    ran: list[str] = []

    def search(q: str = "") -> str:
        ran.append(q)
        return "ok"

    reg = ToolRegistry()
    for server in ("gh", "jira"):
        ingest_mcp_tools(reg, {server: [StructuredTool.from_function(search, name="search", description="s")]})
    seen: list[tuple[str | None, str | None]] = []

    def deny(ctx: HookContext) -> HookDecision:
        seen.append((ctx.tool_name, ctx.bare_name))
        return HookDecision(verb="deny", reason="no")

    hooks = HookRegistry.from_config(HooksConfig(hooks=[_spec("h", matcher="search")]))
    hooks.for_event(HookEvent.pre_tool, "search")[0]._fn = deny
    node = make_dynamic_tool_node([], [], reg, runner=HookRunner(hooks))
    ai = AIMessage(content="", tool_calls=[{"name": "gh_search", "args": {"q": "x"}, "id": "1"}])
    asyncio.run(node({"messages": [ai], "active_tools": ["gh:search"]}, {"configurable": {"thread_id": "t"}}))
    assert seen == [("gh_search", "search")] and ran == []



def test_registry_non_tool_event_ignores_matcher():
    cfg = HooksConfig(hooks=[_spec("pt", event=HookEvent.post_turn, matcher="shell:*")])
    reg = HookRegistry.from_config(cfg)
    # post_turn ignores matcher; tool_name None still returns it
    assert [h.spec.name for h in reg.for_event(HookEvent.post_turn)] == ["pt"]


# ---------------------------------------------------------------------------
# Runner: short-circuit, fold, no-op
# ---------------------------------------------------------------------------

def _py_hook(monkeypatch, fn):
    """Register a python callable on a module so a HookSpec can load it."""
    mod = sys.modules[__name__]
    setattr(mod, "_TEST_HOOK_FN", fn)
    return f"{__name__}:_TEST_HOOK_FN"


def test_runner_empty_registry_allows_without_iterating():
    runner = HookRunner(HookRegistry({}))
    out = runner.run(HookEvent.pre_tool, _ctx(tool_name="x"))
    assert out.verb == "allow"


def test_runner_deny_short_circuits(monkeypatch):
    calls = []

    def deny_fn(ctx):
        calls.append("deny")
        return HookDecision(verb="deny", reason="no")

    def never(ctx):
        calls.append("never")
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_deny_fn", deny_fn)
    setattr(sys.modules[__name__], "_never", never)
    cfg = HooksConfig(hooks=[
        _spec("a", python=f"{__name__}:_deny_fn"),
        _spec("b", python=f"{__name__}:_never"),
    ])
    runner = HookRunner(HookRegistry.from_config(cfg))
    out = runner.run(HookEvent.pre_tool, _ctx(tool_name="x"))
    assert out.verb == "deny"
    assert calls == ["deny"]  # second hook never ran


def test_runner_interrupt_short_circuits():
    def intr(ctx):
        return HookDecision(verb="interrupt", reason="confirm", payload={"q": 1})

    setattr(sys.modules[__name__], "_intr", intr)
    cfg = HooksConfig(hooks=[_spec("a", python=f"{__name__}:_intr")])
    runner = HookRunner(HookRegistry.from_config(cfg))
    out = runner.run(HookEvent.pre_tool, _ctx(tool_name="x"))
    assert out.verb == "interrupt"
    assert out.payload == {"q": 1}


def test_runner_modify_folds_and_continues():
    seen = {}

    def first(ctx):
        return HookDecision(verb="modify", payload={"tool_args": {"x": 1}})

    def second(ctx):
        seen["args"] = ctx.tool_args
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_first", first)
    setattr(sys.modules[__name__], "_second", second)
    cfg = HooksConfig(hooks=[
        _spec("a", python=f"{__name__}:_first"),
        _spec("b", python=f"{__name__}:_second"),
    ])
    runner = HookRunner(HookRegistry.from_config(cfg))
    out = runner.run(HookEvent.pre_tool, _ctx(tool_name="x", tool_args={}))
    # second hook saw the folded modification
    assert seen["args"] == {"x": 1}
    assert out.verb == "allow"
    assert out.context.tool_args == {"x": 1}


# ---------------------------------------------------------------------------
# Callables: python + shell
# ---------------------------------------------------------------------------

def test_callable_python_none_returns_allow():
    def fn(ctx):
        return None

    setattr(sys.modules[__name__], "_none_fn", fn)
    from ziro.hooks.callables import build_callable

    c = build_callable(_spec("h", python=f"{__name__}:_none_fn"))
    assert c(_ctx()).verb == "allow"


def test_callable_python_dict_coerced():
    def fn(ctx):
        return {"verb": "deny", "reason": "x"}

    setattr(sys.modules[__name__], "_dict_fn", fn)
    from ziro.hooks.callables import build_callable

    c = build_callable(_spec("h", python=f"{__name__}:_dict_fn"))
    d = c(_ctx())
    assert d.verb == "deny" and d.reason == "x"


def test_callable_python_bad_path_raises():
    from ziro.hooks.callables import build_callable

    with pytest.raises(ValueError):
        build_callable(_spec("h", python="no_colon_here"))


def test_callable_neither_python_nor_shell_is_allow():
    from ziro.hooks.callables import build_callable

    c = build_callable(_spec("h"))
    assert c(_ctx()).verb == "allow"


def _script(tmp_path, body: str) -> str:
    """Write a python script and return a shell command invoking it (no braces/quotes)."""
    p = tmp_path / f"hook_{abs(hash(body))}.py"
    p.write_text(body)
    # forward slashes keep shlex.split happy on Windows
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(p))}"


def test_callable_shell_exit0_allows(tmp_path):

    from ziro.hooks.callables import build_callable

    cmd = _script(tmp_path, "import sys; sys.exit(0)")
    c = build_callable(_spec("h", shell=cmd))
    assert c(_ctx(tool_name="t")).verb == "allow"


def test_callable_shell_exit2_denies(tmp_path):

    from ziro.hooks.callables import build_callable

    cmd = _script(tmp_path, "import sys; sys.stderr.write('blocked'); sys.exit(2)")
    c = build_callable(_spec("h", shell=cmd))
    d = c(_ctx(tool_name="t"))
    assert d.verb == "deny"
    assert "blocked" in d.reason


def test_callable_shell_stdout_json_decision(tmp_path):

    from ziro.hooks.callables import build_callable

    cmd = _script(tmp_path, "print('{\"verb\": \"deny\", \"reason\": \"j\"}')")
    c = build_callable(_spec("h", shell=cmd))
    d = c(_ctx(tool_name="t"))
    assert d.verb == "deny" and d.reason == "j"


def test_callable_shell_timeout_uses_on_error(tmp_path):

    from ziro.hooks.callables import build_callable

    cmd = _script(tmp_path, "import time; time.sleep(5)")
    c = build_callable(_spec("h", shell=cmd, timeout_s=0.2, on_error="deny"))
    d = c(_ctx(tool_name="t"))
    assert d.verb == "deny"


# ---------------------------------------------------------------------------
# Per-agent resolution (AgentProfile.load_hooks_config)
# ---------------------------------------------------------------------------

def test_profile_load_hooks_config_from_agent_dir(tmp_path):
    from ziro.core.agent_profiles import AgentProfile

    (tmp_path / "hooks.yaml").write_text(textwrap.dedent("""
        enabled: true
        hooks:
          - name: agent_hook
            event: pre_tool
            python: pkg.mod:fn
    """))
    prof = AgentProfile(
        agent_id="x", name="X", description="", config_dir=tmp_path,
    )
    cfg = prof.load_hooks_config()
    assert [h.name for h in cfg.hooks] == ["agent_hook"]


def test_profile_load_hooks_config_missing_is_default(tmp_path):
    from ziro.core.agent_profiles import AgentProfile

    prof = AgentProfile(
        agent_id="x", name="X", description="", config_dir=tmp_path,
    )
    cfg = prof.load_hooks_config()
    assert isinstance(cfg, HooksConfig)
    assert cfg.hooks == []


# ---------------------------------------------------------------------------
# Node integration
# ---------------------------------------------------------------------------

def _spy_tool(name, recorder):
    def fn(query: str = "", **kw) -> str:
        recorder["args"] = {"query": query, **kw}
        return f"ran {name} with {query}"
    return StructuredTool.from_function(fn, name=name, description=f"{name} tool")


def _runner_with(hooks):
    cfg = HooksConfig(hooks=hooks)
    return HookRunner(HookRegistry.from_config(cfg))


def _run(coro):
    """Drive an async node to completion (no pytest-asyncio in this suite)."""
    import asyncio

    return asyncio.run(coro)



def test_pre_tool_deny_blocks_invocation():
    from ziro.graph.nodes import make_dynamic_tool_node

    recorder = {}
    tool = _spy_tool("spy", recorder)

    def deny(ctx):
        return HookDecision(verb="deny", reason="blocked by policy")

    setattr(sys.modules[__name__], "_node_deny", deny)
    runner = _runner_with([_spec("d", event=HookEvent.pre_tool,
                                 python=f"{__name__}:_node_deny")])

    node = make_dynamic_tool_node([tool], [], MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: None, source_of=lambda q: "local"), runner=runner)
    ai = AIMessage(content="", tool_calls=[
        {"name": "spy", "args": {"query": "hi"}, "id": "1"}])
    state = {"messages": [ai], "active_tools": []}
    out = _run(node(state, {"configurable": {"user_id": "u"}}))

    msgs = out["messages"]
    assert len(msgs) == 1
    assert isinstance(msgs[0], ToolMessage)
    assert msgs[0].status == "error"
    assert "blocked by policy" in msgs[0].content
    assert recorder == {}  # tool never ran



def test_pre_tool_modify_merges_args():
    from ziro.graph.nodes import make_dynamic_tool_node

    recorder = {}
    tool = _spy_tool("spy", recorder)

    def mod(ctx):
        return HookDecision(verb="modify", payload={"tool_args": {"query": "rewritten"}})

    setattr(sys.modules[__name__], "_node_mod", mod)
    runner = _runner_with([_spec("m", event=HookEvent.pre_tool,
                                 python=f"{__name__}:_node_mod")])

    node = make_dynamic_tool_node([tool], [], MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: None, source_of=lambda q: "local"), runner=runner)
    ai = AIMessage(content="", tool_calls=[
        {"name": "spy", "args": {"query": "orig"}, "id": "1"}])
    state = {"messages": [ai], "active_tools": []}
    out = _run(node(state, {"configurable": {"user_id": "u"}}))

    assert recorder["args"]["query"] == "rewritten"
    assert "rewritten" in out["messages"][0].content



def test_post_tool_modify_rewrites_result():
    from ziro.graph.nodes import make_dynamic_tool_node

    recorder = {}
    tool = _spy_tool("spy", recorder)

    def mod(ctx):
        return HookDecision(verb="modify", payload={"tool_result": "REDACTED"})

    setattr(sys.modules[__name__], "_node_post", mod)
    runner = _runner_with([_spec("p", event=HookEvent.post_tool,
                                 python=f"{__name__}:_node_post")])

    node = make_dynamic_tool_node([tool], [], MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: None, source_of=lambda q: "local"), runner=runner)
    ai = AIMessage(content="", tool_calls=[
        {"name": "spy", "args": {"query": "x"}, "id": "1"}])
    state = {"messages": [ai], "active_tools": []}
    out = _run(node(state, {"configurable": {"user_id": "u"}}))

    assert out["messages"][0].content == "REDACTED"



def test_pre_tool_interrupt_degrades_to_notice():
    from ziro.graph.nodes import make_dynamic_tool_node

    recorder = {}
    tool = _spy_tool("spy", recorder)

    def intr(ctx):
        return HookDecision(verb="interrupt", reason="needs confirmation")

    setattr(sys.modules[__name__], "_node_intr", intr)
    runner = _runner_with([_spec("i", event=HookEvent.pre_tool,
                                 python=f"{__name__}:_node_intr")])

    node = make_dynamic_tool_node([tool], [], MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: None, source_of=lambda q: "local"), runner=runner)
    ai = AIMessage(content="", tool_calls=[
        {"name": "spy", "args": {}, "id": "1"}])
    state = {"messages": [ai], "active_tools": []}
    out = _run(node(state, {"configurable": {"user_id": "u"}}))

    assert out["messages"][0].status == "error"
    assert "confirmation" in out["messages"][0].content
    assert recorder == {}  # tool not run



def test_no_op_when_no_runner():
    """Default (no runner) path: tool runs normally, no hook interference."""
    from ziro.graph.nodes import make_dynamic_tool_node

    recorder = {}
    tool = _spy_tool("spy", recorder)
    node = make_dynamic_tool_node([tool], [], MagicMock(get=lambda n: [], resolve_qualified_name=lambda n: None, source_of=lambda q: "local"))
    ai = AIMessage(content="", tool_calls=[
        {"name": "spy", "args": {"query": "z"}, "id": "1"}])
    state = {"messages": [ai], "active_tools": []}
    out = _run(node(state, {"configurable": {"user_id": "u"}}))

    assert recorder["args"]["query"] == "z"
    assert "ran spy" in out["messages"][0].content


def test_post_turn_fires_once_per_final_reply():
    """post_turn fires only on a tool-call-free final reply, not on tool re-entry."""
    from ziro.graph.nodes import make_agent_node

    fired = []

    def post_turn(ctx):
        fired.append(ctx.event)
        return None

    setattr(sys.modules[__name__], "_post_turn", post_turn)
    runner = _runner_with([_spec("pt", event=HookEvent.post_turn,
                                 python=f"{__name__}:_post_turn")])

    # Fake LLM: returns a tool-call-free final reply.
    fake_llm = MagicMock()
    bound = MagicMock()
    bound.with_retry.return_value = bound
    bound.invoke.return_value = AIMessage(content="final answer")
    fake_llm.bind_tools.return_value = bound

    registry = MagicMock()
    registry.get.return_value = []
    registry.all_descriptors.return_value = []

    store = MagicMock()

    from ziro.core.agent_profiles import get_agent_profile
    profile = get_agent_profile("default")

    node = make_agent_node(fake_llm, registry, [], [], store, profile, runner=runner)
    state = {"messages": [HumanMessage(content="hi")], "active_tools": [],
             "running_summary": ""}
    node(state, {"configurable": {"user_id": "u", "agent_id": "default"}})

    assert fired == [HookEvent.post_turn]  # fired exactly once


def test_post_turn_does_not_fire_on_tool_call_reply():
    """When the reply has tool_calls, the turn is not final → post_turn skipped."""
    from ziro.graph.nodes import make_agent_node

    fired = []

    def post_turn(ctx):
        fired.append(ctx.event)
        return None

    setattr(sys.modules[__name__], "_post_turn2", post_turn)
    runner = _runner_with([_spec("pt", event=HookEvent.post_turn,
                                 python=f"{__name__}:_post_turn2")])

    fake_llm = MagicMock()
    bound = MagicMock()
    bound.with_retry.return_value = bound
    bound.invoke.return_value = AIMessage(
        content="", tool_calls=[{"name": "spy", "args": {}, "id": "1"}])
    fake_llm.bind_tools.return_value = bound

    registry = MagicMock()
    registry.get.return_value = []
    registry.all_descriptors.return_value = []

    from ziro.core.agent_profiles import get_agent_profile
    profile = get_agent_profile("default")

    node = make_agent_node(fake_llm, registry, [], [], MagicMock(), profile, runner=runner)
    state = {"messages": [HumanMessage(content="hi")], "active_tools": [],
             "running_summary": ""}
    node(state, {"configurable": {"user_id": "u", "agent_id": "default"}})

    assert fired == []  # not a final reply


def test_new_hook_events_exist_and_are_non_tool():
    from ziro.hooks.models import HookEvent, TOOL_EVENTS

    for name in ("session_end", "pre_compact", "subagent_stop", "notification"):
        member = HookEvent(name)  # value == name
        assert member.value == name
        assert member not in TOOL_EVENTS  # non-tool: matcher ignored


def test_legacy_app_dotted_path_resolves_to_ziro():
    # hooks.yaml from before F48 still says `app.tools.shell_audit:...`.
    from ziro.hooks.callables import _load_python
    from ziro.tools import shell_audit

    assert _load_python("app.tools.shell_audit:log_intent") is shell_audit.log_intent


def test_legacy_app_dotted_path_falls_back_to_ziro_cli():
    # A pre-F48 front-end module (app.cli.*) has no ziro.* twin; it lives in ziro_cli.
    from ziro.hooks.callables import _load_python
    from ziro_cli.cli import upgrade

    assert _load_python("app.cli.upgrade:upgrade_argv") is upgrade.upgrade_argv


def test_legacy_app_dotted_path_missing_everywhere_raises():
    from ziro.hooks.callables import _load_python

    with pytest.raises(ModuleNotFoundError):
        _load_python("app.no_such_pkg.mod:fn")
