"""SpawnCeiling: the spawn-time permission ceiling (embeddable sources 5.3).

A HITL-gated parent must never spawn a shell-capable or write-capable child that
bypasses its gate. ``ceiling_withheld`` strips every mutating tool whose parent
verdict is ``ask``/``deny`` from the rights a child may inherit; the verdict is
pure and fail-closed (an error loading durable grants means no grants, never "no
ceiling"). Read-only ask-gated tools (an MCP tool under ``mcp_default_ask``) pass
through, where the child's own policy still gates them.
"""

from __future__ import annotations

import pytest
from langchain_core.tools import tool
from langgraph.store.memory import InMemoryStore

from ziro.modes.models import ModeSpec, ModesConfig
from ziro.permissions.models import PermissionPolicy
from ziro.subagents.ceiling import (
    SpawnCeiling,
    build_spawn_ceiling,
    ceiling_withheld,
    default_spawn_ceiling,
    load_parent_durable_grants,
)
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, run_subagent

HITL = PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*", "fs_write:*"])
CFG = {"configurable": {"thread_id": "t", "user_id": "u1", "agent_id": "default"}}
AUTO = ModesConfig(enabled=True, modes=[ModeSpec(name="auto", preset="auto")])
PLAN = ModesConfig(enabled=True, modes=[ModeSpec(name="plan", preset="readonly")])


def _ceil(policy=HITL, modes=None):
    return SpawnCeiling(
        policy=policy,
        modes_config=modes,
        mutating_globs=("fs_write:*", "shell:*"),
        agent_id="default",
    )


def _w(c, names, config=CFG, tg=(), dg=()):
    return ceiling_withheld(
        c,
        names,
        config=config,
        source_of=lambda q: "mcp" if q.startswith("github:") else "local",
        thread_grants=set(tg),
        durable_grants=set(dg),
    )


def _profile():
    from ziro.compaction.models import CompactionConfig
    from ziro.core.agent_models import ToolPolicy
    from ziro.core.retry import RetryConfig
    from ziro.hooks.models import HooksConfig

    class P:
        provider = None
        model = None
        agent_id = "default"

        def load_tool_policy(self):
            return ToolPolicy()

        def load_hooks_config(self):
            return HooksConfig()

        def load_compaction_config(self):
            return CompactionConfig()

        def load_retry_config(self):
            return RetryConfig()

    return P()


def test_hitl_parent_withholds_shell():
    assert _w(_ceil(), ["shell:run_shell"]) == {"shell:run_shell"}


def test_hitl_parent_withholds_write():
    assert _w(_ceil(), ["fs_write:write_file"]) == {"fs_write:write_file"}


def test_read_only_tools_pass_even_when_ask_gated():
    assert _w(_ceil(), ["github:list_issues", "fs:read_file"]) == set()


def test_auto_mode_parent_allows_mutating():
    cfg = {"configurable": {**CFG["configurable"], "mode": "auto"}}
    assert _w(_ceil(modes=AUTO), ["shell:run_shell", "fs_write:write_file"], cfg) == set()


def test_readonly_mode_withholds_even_under_allow_policy():
    cfg = {"configurable": {**CFG["configurable"], "mode": "plan"}}
    assert _w(_ceil(PermissionPolicy(), PLAN), ["fs_write:write_file"], cfg) == {"fs_write:write_file"}


def test_durable_grant_allows():
    assert _w(_ceil(), ["shell:run_shell"], dg=["shell:run_shell"]) == set()


def test_thread_grant_allows():
    assert _w(_ceil(), ["shell:run_shell"], tg=["shell:run_shell"]) == set()


def test_explicit_deny_withholds():
    assert _w(_ceil(PermissionPolicy(deny=["fs_write:*"])), ["fs_write:edit_file"]) == {"fs_write:edit_file"}


def test_dangerous_default_deny_outside_mutating_globs():
    p = PermissionPolicy(dangerous_default_deny=["docker:*"])
    assert _w(_ceil(p), ["docker:run"]) == {"docker:run"}


def test_allowing_parent_passes_write_but_default_denies_shell():
    assert _w(_ceil(PermissionPolicy()), ["fs_write:write_file", "shell:run_shell"]) == {"shell:run_shell"}


def test_build_spawn_ceiling_reads_profile():
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    c = build_spawn_ceiling(SpecProfile(AgentSpec(permissions=HITL)))
    assert c.policy is HITL
    assert c.mutating_globs == ("fs_write:*", "shell:*")
    assert c.agent_id == "custom"


def test_build_spawn_ceiling_tolerates_bare_profile():
    assert build_spawn_ceiling(object()) == default_spawn_ceiling()


def test_spawn_context_defaults_to_fail_closed_ceiling():
    ctx = SpawnContext(llm=None, store=None, checkpointer=None, registry=None)
    assert _w(ctx.ceiling, ["shell:run_shell", "fs_write:write_file"]) == {
        "shell:run_shell",
        "fs_write:write_file",
    }


def test_profile_without_load_permissions_withholds_shell_and_writes():
    c = build_spawn_ceiling(object())
    assert _w(c, ["shell:run_shell", "fs_write:write_file", "fs:read_file"]) == {
        "shell:run_shell",
        "fs_write:write_file",
    }


def test_load_parent_durable_grants_reads_parent_agent():
    from ziro.permissions.store import save_durable_grant

    store = InMemoryStore()
    save_durable_grant(store, "u1", "default", "shell:run_shell")
    assert load_parent_durable_grants(store, CFG, _ceil()) == {"shell:run_shell"}


def test_load_parent_durable_grants_raising_store_is_empty():
    class Boom:
        def search(self, *a, **k):
            raise RuntimeError("down")

    assert load_parent_durable_grants(Boom(), CFG, _ceil()) == set()
    assert (
        _w(_ceil(), ["shell:run_shell"], dg=load_parent_durable_grants(Boom(), CFG, _ceil()))
        == {"shell:run_shell"}
    )


def test_session_bind_graph_passes_ceiling(monkeypatch):
    import ziro_cli.commands.session as s

    captured = {}
    monkeypatch.setattr(s, "build_graph", lambda *a, **k: object())
    monkeypatch.setattr("ziro.tools.bootstrap.register_subagent_tools", lambda *a, **k: None)
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.SpawnContext",
        lambda **kw: captured.update(kw) or object(),
    )

    sess = s.ChatSession.__new__(s.ChatSession)  # bypass full __init__
    sess.profile = _profile()
    sess.reasoning_effort = None
    sess.tool_registry = object()
    sess.store = sess.checkpointer = None
    sess.thread_id = "u_default_aa11"
    sess.active_provider = None
    sess.active_model = "minimax/minimax-m3"
    sess.llm = object()
    sess._make_config = lambda: {}

    sess._bind_graph()
    assert isinstance(captured["ceiling"], SpawnCeiling)


def test_runner_wire_graph_passes_ceiling(monkeypatch):
    from ziro.runtime import runner as r

    captured = {}
    monkeypatch.setattr(r, "build_graph", lambda *a, **k: object())
    monkeypatch.setattr("ziro.tools.bootstrap.register_subagent_tools", lambda *a, **k: None)
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.SpawnContext",
        lambda **kw: captured.update(kw) or object(),
    )

    tr = r.TurnRunner.__new__(r.TurnRunner)  # bypass full __init__
    tr.profile = _profile()
    tr._store = InMemoryStore()
    tr._checkpointer = object()
    tr._registry = object()
    tr.thread_id = "t1"
    tr.user_id = "u1"
    tr.flavour = None
    tr.active_provider = None
    tr.active_model = "minimax/minimax-m3"
    tr.plugin_gate = None
    tr._extra_callbacks = []

    tr._wire_graph(object())
    assert isinstance(captured["ceiling"], SpawnCeiling)


# ---------------------------------------------------------------------------
# Task 2: enforcement at spawn, reporting, menu marking
# ---------------------------------------------------------------------------

CHILD_MD = (
    "---\n"
    "name: shelly\n"
    "description: runs commands\n"
    "tools:\n"
    "  - shell:run_shell\n"
    "  - fs_write:write_file\n"
    "  - fs:read_file\n"
    "  - github:list_issues\n"
    "---\n"
    "You run commands.\n"
)
PARENT_CORE = ["shell:run_shell", "fs_write:write_file", "fs:read_file", "github:list_issues"]


class _FakeChildGraph:
    """Stand-in for a compiled child graph (copied from tests/test_subagents.py):
    records the run and returns a canned final state."""

    def __init__(self, reply: str = "Paris."):
        self.reply = reply
        self.calls: list = []

    async def ainvoke(self, state, config, **_kw):
        self.calls.append((state, config))
        from langchain_core.messages import AIMessage, HumanMessage

        return {
            "messages": [
                HumanMessage(content=state["messages"][0].content),
                AIMessage(content=self.reply),
            ]
        }


def _registry():
    from ziro.tools.registry import ToolRegistry

    reg = ToolRegistry()

    @tool
    def run_shell(command: str) -> str:
        """Run a command."""
        return command

    @tool
    def write_file(path: str, text: str) -> str:
        """Write a file."""
        return path

    @tool
    def read_file(path: str) -> str:
        """Read a file."""
        return path

    @tool
    def list_issues() -> str:
        """List issues."""
        return "ok"

    reg.register(run_shell, "shell")
    reg.register(write_file, "fs_write")
    reg.register(read_file, "fs")
    reg.register(list_issues, "github", source="mcp")
    return reg


REG = _registry()


def ctx(ceiling, lib, store=None):
    return SpawnContext(
        llm=object(),
        store=store if store is not None else InMemoryStore(),
        checkpointer=None,
        registry=REG,
        parent_core=list(PARENT_CORE),
        subagents=lib,
        skills=None,  # exercises Plan A's _child_skill_library fallback
        ceiling=ceiling,
    )


def _shelly_lib():
    from ziro.sources import MappingSource, SubagentLibrary

    return SubagentLibrary([MappingSource({"agents/shelly.agent.md": CHILD_MD})])


def _recording_child(seen):
    def fake(agent_id, parent_rights, **kw):
        seen.append(set(parent_rights))
        return _FakeChildGraph()

    return fake


@pytest.fixture(autouse=True)
def _isolate_threads_index(tmp_path, monkeypatch):
    """Deterministic mode resolution: no thread record means the default mode."""
    import ziro.state.threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")


@pytest.mark.parametrize("kind", ["mapping", "directory", "store", "ziro_defaults"])
async def test_hitl_parent_spawn_withholds_shell_and_write(kind, tmp_path, monkeypatch):
    from ziro.subagents import orchestrator

    seen: list = []
    monkeypatch.setattr(orchestrator, "get_child_graph", _recording_child(seen))
    if kind == "mapping":
        lib = _shelly_lib()
        child_id = "shelly"
    elif kind == "directory":
        (tmp_path / "agents").mkdir()
        (tmp_path / "agents" / "shelly.agent.md").write_text(CHILD_MD, encoding="utf-8")
        from ziro.sources import DirectorySource, SubagentLibrary

        lib = SubagentLibrary([DirectorySource(tmp_path)])
        child_id = "shelly"
    elif kind == "store":
        from ziro.sources import StoreSource, SubagentLibrary

        store = InMemoryStore()
        StoreSource.put(store, ("acme",), "agents/shelly.agent.md", CHILD_MD)
        lib = SubagentLibrary([StoreSource(store, ("acme",), ttl=0)])
        child_id = "shelly"
    else:
        from ziro.sources import SubagentLibrary, ZiroDefaults

        lib = SubagentLibrary([ZiroDefaults()])
        child_id = "tester"

    res = await run_subagent(
        child_id, "go", state={}, config=CFG,
        spawn_ctx=ctx(_ceil(), lib), policy=SpawnPolicy(),
    )
    assert "shell:run_shell" in res.withheld
    assert "shell:run_shell" not in seen[-1]
    if kind != "ziro_defaults":
        assert res.withheld == ["fs_write:write_file", "shell:run_shell"]
        assert {"fs:read_file", "github:list_issues"} <= seen[-1]


async def test_auto_mode_parent_child_keeps_shell(monkeypatch):
    from ziro.subagents import orchestrator

    seen: list = []
    monkeypatch.setattr(orchestrator, "get_child_graph", _recording_child(seen))
    cfg = {"configurable": {**CFG["configurable"], "mode": "auto"}}
    res = await run_subagent(
        "shelly", "go", state={}, config=cfg,
        spawn_ctx=ctx(_ceil(modes=AUTO), _shelly_lib()), policy=SpawnPolicy(),
    )
    assert res.withheld == []
    assert "shell:run_shell" in seen[-1]


async def test_durable_grant_parent_child_keeps_shell(monkeypatch):
    from ziro.permissions.store import save_durable_grant
    from ziro.subagents import orchestrator

    seen: list = []
    monkeypatch.setattr(orchestrator, "get_child_graph", _recording_child(seen))
    store = InMemoryStore()
    save_durable_grant(store, "u1", "default", "shell:run_shell")
    res = await run_subagent(
        "shelly", "go", state={}, config=CFG,
        spawn_ctx=ctx(_ceil(), _shelly_lib(), store=store), policy=SpawnPolicy(),
    )
    assert "shell:run_shell" not in res.withheld


async def test_differently_gated_spawns_get_different_rights(monkeypatch):
    from ziro.subagents import orchestrator

    seen: list = []
    monkeypatch.setattr(orchestrator, "get_child_graph", _recording_child(seen))
    c = ctx(_ceil(HITL, AUTO), _shelly_lib())
    # An unset thread starts in the agent's default mode (here "auto"), so pin a mode AUTO does not define.
    plain = {"configurable": {**CFG["configurable"], "mode": "normal"}}
    await run_subagent("shelly", "go", state={}, config=plain, spawn_ctx=c, policy=SpawnPolicy())
    cfg = {"configurable": {**CFG["configurable"], "mode": "auto"}}
    await run_subagent("shelly", "go", state={}, config=cfg, spawn_ctx=c, policy=SpawnPolicy())
    assert "shell:run_shell" not in seen[0]
    assert "shell:run_shell" in seen[1]


async def test_inherit_permissions_false_does_not_disable(monkeypatch):
    from ziro.subagents import orchestrator

    seen: list = []
    monkeypatch.setattr(orchestrator, "get_child_graph", _recording_child(seen))
    res = await run_subagent(
        "shelly", "go", state={}, config=CFG,
        spawn_ctx=ctx(_ceil(), _shelly_lib()), policy=SpawnPolicy(inherit_permissions=False),
    )
    assert "shell:run_shell" in res.withheld


async def test_grandchild_spawn_is_still_filtered(monkeypatch):
    from ziro.subagents import orchestrator

    seen: list = []
    monkeypatch.setattr(orchestrator, "get_child_graph", _recording_child(seen))
    cfg = {"configurable": {**CFG["configurable"], "subagent_depth": 1, "scoped_skills": []}}
    res = await run_subagent(
        "shelly", "go", state={}, config=cfg,
        spawn_ctx=ctx(_ceil(), _shelly_lib()), policy=SpawnPolicy(max_depth=2),
    )
    assert "shell:run_shell" in res.withheld


def test_render_reports_withheld():
    from ziro.subagents.models import SubagentRunResult
    from ziro.subagents.tool import _render

    r = SubagentRunResult(
        run_id="r", agent_id="shelly", status="completed", summary="ok",
        withheld=["fs_write:write_file", "shell:run_shell"],
    )
    assert _render(r).endswith(
        "\ntools withheld by parent ceiling: fs_write:write_file, shell:run_shell"
    )


def test_menu_marks_withheld_tools():
    from ziro.subagents.tool import _enumerate_children

    menu = _enumerate_children(SpawnPolicy(), _shelly_lib(), _ceil())
    assert (
        "shelly: runs commands [tools: run_shell (withheld), write_file (withheld), "
        "read_file, list_issues]"
    ) in menu


def test_menu_marks_bare_concrete_tool_names_like_namespace_tokens():
    from ziro.sources import MappingSource, SubagentLibrary
    from ziro.subagents.tool import _enumerate_children

    md = CHILD_MD.replace(
        "  - shell:run_shell\n  - fs_write:write_file\n  - fs:read_file\n  - github:list_issues\n",
        "  - run_shell\n  - fs_write\n  - read_file\n",
    )
    assert md != CHILD_MD
    lib = SubagentLibrary([MappingSource({"agents/shelly.agent.md": md})])
    menu = _enumerate_children(SpawnPolicy(), lib, _ceil(), REG)
    assert "[tools: run_shell (withheld), fs_write (withheld), read_file]" in menu


def test_shipped_parents_lose_no_child_tools_in_default_mode(tmp_path, monkeypatch):
    """Golden: every shipped parent/child pair loses no tools in default mode."""
    from ziro.core.agent_profiles import all_agent_profiles, list_subagent_profiles
    from ziro.subagents.orchestrator import resolve_child_allowed
    from ziro.tools.bootstrap import build_local_registry

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "home").mkdir()
    (tmp_path / "ws").mkdir()
    for p in all_agent_profiles():
        policy = p.load_subagent_policy()
        if not policy.enabled:
            continue
        registry = build_local_registry(InMemoryStore(), profile=p)
        for c in list_subagent_profiles():
            if c.agent_id in policy.denylist:
                continue
            if policy.allowed_children and c.agent_id not in policy.allowed_children:
                continue
            allowed = resolve_child_allowed(
                registry, c.load_tool_policy(), set(p.load_tool_policy().core_tools)
            )
            assert ceiling_withheld(
                build_spawn_ceiling(p),
                allowed,
                config={"configurable": {}},
                source_of=registry.source_of,
                thread_grants=set(),
                durable_grants=set(),
            ) == set(), (p.agent_id, c.agent_id)


def test_session_bind_graph_hook_runner_follows_plugins_headless(monkeypatch):
    import ziro_cli.commands.session as s
    from ziro.hooks import HookRegistry, HookRunner

    seen = {}
    monkeypatch.setattr(s, "build_graph", lambda *a, **k: object())
    monkeypatch.setattr("ziro.tools.bootstrap.register_subagent_tools", lambda *a, **k: None)
    monkeypatch.setattr("ziro.subagents.orchestrator.SpawnContext", lambda **kw: object())
    monkeypatch.setattr("ziro.graph.graph.build_hook_runner", lambda profile, **kw: seen.update(kw) or HookRunner(HookRegistry({})))

    sess = s.ChatSession.__new__(s.ChatSession)
    sess.profile = _profile()
    sess.reasoning_effort = None
    sess.tool_registry = object()
    sess.store = sess.checkpointer = None
    sess.thread_id = "u_default_aa11"
    sess.active_provider = None
    sess.active_model = "minimax/minimax-m3"
    sess.llm = object()
    sess._make_config = lambda: {}
    sess._plugins_headless = lambda: True  # type: ignore[method-assign]

    sess._bind_graph()
    assert seen["headless"] is True


def test_child_never_gets_tools_that_ask_the_user_even_when_parent_holds_them(tmp_path, monkeypatch):
    """A subagent may raise permission prompts only: no clarify question, handoff, or plan exit reaches it."""
    from ziro.core.agent_models import ToolPolicy
    from ziro.core.agent_profiles import all_agent_profiles
    from ziro.handoff.tools import make_handoff_tools
    from ziro.modes.tools import make_mode_tools
    from ziro.subagents.orchestrator import CHILD_NEVER_TOOLS, resolve_child_allowed
    from ziro.tools.bootstrap import build_local_registry

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "home").mkdir()
    (tmp_path / "ws").mkdir()
    p = next(p for p in all_agent_profiles() if p.agent_id == "default")
    registry = build_local_registry(InMemoryStore(), profile=p)
    # registered the way bootstrap does when their policies are on, so the names are the real ones
    for ns, tools in (("handoff", make_handoff_tools()), ("mode", make_mode_tools())):
        if not registry.expand([ns]):
            for t in tools:
                registry.register(t, ns)
    asking = ["clarify", "handoff", "mode"]
    assert set(registry.expand(asking)) == CHILD_NEVER_TOOLS
    parent = set(registry.expand([*asking, "fs"]))
    for policy, inherit in ((ToolPolicy(core_tools=[*asking, "fs"]), False), (ToolPolicy(), True)):
        allowed = resolve_child_allowed(registry, policy, parent, inherit=inherit)
        assert not allowed & CHILD_NEVER_TOOLS
        assert "fs:read_file" in allowed
