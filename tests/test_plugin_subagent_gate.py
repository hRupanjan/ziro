from pathlib import Path

import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry

# Config the gate helpers read: only ``configurable`` matters here.
_CONFIG = {"configurable": {"thread_id": "t1"}}


def _plugin_with_agent(tmp_path, pid, agent_name):
    root = tmp_path / pid.replace("/", "_")
    (root / "agents").mkdir(parents=True)
    (root / "agents" / f"{agent_name}.md").write_text("# body", encoding="utf-8")
    return Plugin(
        id=pid, name=pid.rsplit("/", 1)[-1],
        source=PluginSource(kind="local", locator=str(root)),
        components=[PluginComponent(kind="agent", name=agent_name,
                                    path=f"agents/{agent_name}.md")],
    )


def test_owners_map_and_union(tmp_path, monkeypatch):
    p = _plugin_with_agent(tmp_path, "cc/caveman", "cs-caveman-mode")
    p.enabled = False  # globally off, still surfaced (union)
    reg = PluginRegistry()
    reg.add(p)
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    specs = disc.enabled_plugin_agent_specs()
    assert any(sid == "caveman:cs-caveman-mode" for sid, _ in specs)
    assert disc.plugin_subagent_owners() == {"caveman:cs-caveman-mode": "cc/caveman"}


# --- _plugin_gate: the spawn-decline decision (tool.py) ----------------------
# _plugin_gate does function-local imports of ``plugin_subagent_owners`` and
# ``active_ids_from_configurable`` FROM ``ziro.plugins.discovery`` at call time,
# so monkeypatching those two names on the discovery module is what the gate sees.

def test_plugin_gate_none_for_native_subagent(monkeypatch):
    from ziro.subagents.tool import _plugin_gate

    # A native (non-plugin) subagent id is absent from the owners map → allowed.
    monkeypatch.setattr(disc, "plugin_subagent_owners", lambda: {"caveman:cs": "cc/caveman"})
    monkeypatch.setattr(disc, "active_ids_from_configurable", lambda _c: set())
    assert _plugin_gate("scout", _CONFIG) is None


def test_plugin_gate_none_when_owner_active(monkeypatch):
    from ziro.subagents.tool import _plugin_gate

    monkeypatch.setattr(disc, "plugin_subagent_owners", lambda: {"caveman:cs": "cc/caveman"})
    monkeypatch.setattr(disc, "active_ids_from_configurable", lambda _c: {"cc/caveman"})
    assert _plugin_gate("caveman:cs", _CONFIG) is None


def test_plugin_gate_declines_when_owner_inactive(monkeypatch):
    from ziro.subagents.tool import _plugin_gate

    monkeypatch.setattr(disc, "plugin_subagent_owners", lambda: {"caveman:cs": "cc/caveman"})
    monkeypatch.setattr(disc, "active_ids_from_configurable", lambda _c: set())  # owner NOT active
    msg = _plugin_gate("caveman:cs", _CONFIG)
    assert msg is not None
    assert "caveman:cs" in msg      # names the declined subagent
    assert "cc/caveman" in msg      # names the owning plugin id


def test_plugin_gate_fail_open_on_error(monkeypatch):
    from ziro.subagents.tool import _plugin_gate

    def _boom():
        raise RuntimeError("owners lookup failed")

    monkeypatch.setattr(disc, "plugin_subagent_owners", _boom)
    # Best-effort: any exception inside the gate → None (never raises, fails open).
    assert _plugin_gate("caveman:cs", _CONFIG) is None


# --- _parent_active_ids: child inherits the parent thread's active set --------

def test_parent_active_ids_explicit_wins():
    from ziro.subagents.orchestrator import _parent_active_ids

    # An explicit plugin_active_ids on the parent config wins over thread_id lookup
    # (this is exactly what run_subagent threads into the child config).
    got = _parent_active_ids({"plugin_active_ids": ["cc/a"], "thread_id": "t1"})
    assert got == {"cc/a"}


def test_parent_active_ids_fail_open_on_error(monkeypatch):
    from ziro.subagents.orchestrator import _parent_active_ids

    def _boom(_c):
        raise RuntimeError("resolver failed")

    monkeypatch.setattr(disc, "active_ids_from_configurable", _boom)
    assert _parent_active_ids({"thread_id": "t1"}) == set()


# --- integration: spawn_subagent declines a gated plugin child, never runs it -

def _spawn_ctx():
    from langgraph.store.memory import InMemoryStore

    from ziro.subagents.orchestrator import SpawnContext
    from ziro.tools.registry import ToolRegistry

    return SpawnContext(
        llm=object(), store=InMemoryStore(), checkpointer=None, registry=ToolRegistry(),
    )


async def test_spawn_subagent_declines_gated_plugin_and_skips_run(monkeypatch):
    from langchain_core.messages import ToolMessage
    from langgraph.types import Command

    from ziro.subagents import orchestrator as orch
    from ziro.subagents import tool as subtool
    from ziro.subagents.models import SpawnPolicy

    called = {"run": False}

    async def _sentinel_run(*a, **k):
        called["run"] = True
        raise AssertionError("run_subagent must NOT be called for a gated subagent")

    # spawn_subagent now routes every child through start_background_subagent,
    # which resolves run_subagent from the orchestrator module at call time
    # (not from tool.py's own namespace, which no longer imports it).
    monkeypatch.setattr(orch, "run_subagent", _sentinel_run)
    # Gate the target: it is a plugin-owned subagent whose owner is NOT active.
    monkeypatch.setattr(disc, "plugin_subagent_owners", lambda: {"caveman:cs": "cc/caveman"})
    monkeypatch.setattr(disc, "active_ids_from_configurable", lambda _c: set())

    tools = subtool.make_subagent_tools(_spawn_ctx(), SpawnPolicy())
    spawn = next(t for t in tools if t.name == "spawn_subagent")
    cmd = await spawn.ainvoke({
        "name": "spawn_subagent",
        "type": "tool_call",
        "id": "call-1",
        "args": {
            "agent_id": "caveman:cs",
            "task": "do a thing",
            "state": {"subagent_runs": []},
            "config": {"configurable": {"thread_id": "t1", "user_id": "u1",
                                        "agent_id": "default", "subagent_depth": 0}},
        },
    })
    assert isinstance(cmd, Command)
    msgs = cmd.update["messages"]
    assert len(msgs) == 1 and isinstance(msgs[0], ToolMessage)
    assert "caveman:cs" in msgs[0].content and "cc/caveman" in msgs[0].content
    # The decline short-circuits BEFORE run_subagent, and records no run ref.
    assert called["run"] is False
    assert "subagent_runs" not in cmd.update
