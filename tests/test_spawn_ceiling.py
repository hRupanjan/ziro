"""SpawnCeiling: the spawn-time permission ceiling (embeddable sources 5.3).

A HITL-gated parent must never spawn a shell-capable or write-capable child that
bypasses its gate. ``ceiling_withheld`` strips every mutating tool whose parent
verdict is ``ask``/``deny`` from the rights a child may inherit; the verdict is
pure and fail-closed (an error loading durable grants means no grants, never "no
ceiling"). Read-only ask-gated tools (an MCP tool under ``mcp_default_ask``) pass
through, where the child's own policy still gates them.
"""

from __future__ import annotations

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
from ziro.subagents.orchestrator import SpawnContext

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
    assert _w(ctx.ceiling, ["shell:run_shell"]) == {"shell:run_shell"}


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
