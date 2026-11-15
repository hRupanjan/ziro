# tests/test_plugin_agent_memory_window.py
"""D99: plugin agent autoCompactWindow sets the child's compaction window; memory gives agent-scoped memory tools."""
import dataclasses

import pytest
from langchain_core.tools import tool

from tests.test_plugin_agent_profile import _load
from tests.test_plugin_agent_spawn import CFG, _ctx, _Graph
from ziro.memory.models import MemoryConfig
from ziro.memory.scopes import agent_scope, resolve_scopes
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import run_subagent

AGENTS = {
    "keeper": "---\nname: keeper\ntools: Read\nautoCompactWindow: 50000\nmemory: user\n---\nK\n",
    "local": "---\nname: local\ntools: Read\nmemory: local\n---\nL\n",
    "plain": "---\nname: plain\ntools: Read\n---\nP\n",
}


class _Profile:
    agent_id = "fd:keeper"


def test_cc_memory_scope_mapping():
    from ziro.plugins.agents import cc_memory_scope

    assert [cc_memory_scope(v) for v in ("user", "project", "local", "team", None)] == [
        "user", "project", "project", None, None]


def test_auto_compact_window_replaces_model_window(tmp_path, monkeypatch):
    from ziro.compaction.window import resolve_context_window
    from ziro.core.agent_profiles import get_subagent_profile

    monkeypatch.setattr("ziro.compaction.window._lookup_openrouter_window", lambda model, provider=None: 200000)
    _load(tmp_path, monkeypatch, AGENTS, trusted=True)
    keeper, plain = get_subagent_profile("fd:keeper"), get_subagent_profile("fd:plain")
    assert (keeper.auto_compact_window, plain.auto_compact_window) == (50000, None)
    assert resolve_context_window("any-model", keeper.load_compaction_config()) == 50000
    assert resolve_context_window("any-model", plain.load_compaction_config()) == 200000


def test_memory_maps_to_agent_memory_and_memory_tools(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, AGENTS, trusted=True)
    keeper, local, plain = (get_subagent_profile(f"fd:{n}") for n in ("keeper", "local", "plain"))
    assert (keeper.agent_memory, local.agent_memory, plain.agent_memory) == ("user", "project", None)
    assert keeper.load_tool_policy().core_tools == ["fs:read_file", "memory:*"]
    assert plain.load_tool_policy().core_tools == ["fs:read_file"]


def test_untrusted_memory_agent_gets_no_memory_tools(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, AGENTS)
    assert get_subagent_profile("fd:keeper").load_tool_policy().core_tools == []


def test_agent_memory_key_limits_scopes_to_the_agent(tmp_path):
    base = {"user_id": "u1", "agent_id": "fd:keeper", "workspace": str(tmp_path), "subagent_depth": 1}
    cfg = MemoryConfig()
    assert [s.kind for s in resolve_scopes({"configurable": base}, _Profile(), cfg)] == ["user", "project", "agent"]
    user = resolve_scopes({"configurable": {**base, "agent_memory": "user"}}, _Profile(), cfg)
    assert [(s.kind, s.id, s.workspace) for s in user] == [("agent", "fd:keeper", None)]
    proj = resolve_scopes({"configurable": {**base, "agent_memory": "project"}}, _Profile(), cfg)
    assert [(s.kind, s.workspace) for s in proj] == [("agent", str(tmp_path))]
    assert agent_scope({**base, "agent_memory": "user"}).workspace is None
    assert agent_scope(base).workspace == str(tmp_path)
    assert resolve_scopes({"configurable": {**base, "agent_memory": "user"}}, _Profile(),
                          MemoryConfig(scopes=["user"])) == []


async def test_run_subagent_threads_agent_memory(tmp_path, monkeypatch):
    import ziro.state.threads_index as ti
    from ziro.subagents import orchestrator

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    _load(tmp_path, monkeypatch, AGENTS, trusted=True)
    seen: list = []
    orchestrator.reset_subagent_cache()

    def fake_build(llm, store, cp, *, registry, profile, **k):
        graph = _Graph()
        seen.append(({x.qualified_name for x in registry.all_descriptors()}, graph))
        return graph

    monkeypatch.setattr(orchestrator, "build_graph", fake_build)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())

    @tool
    def save_memory(content: str) -> str:
        """Save."""
        return content

    ctx = _ctx()
    ctx.registry.register(save_memory, "memory")
    ctx = dataclasses.replace(ctx, parent_core=[*ctx.parent_core, "memory:save_memory"])
    for agent, expected in (("fd:keeper", "user"), ("fd:local", "project"), ("fd:plain", "project")):
        await run_subagent(agent, "go", state={}, config=CFG, spawn_ctx=ctx, policy=SpawnPolicy())
        allowed, graph = seen[-1]
        conf = graph.calls[0][1]["configurable"]
        assert conf.get("agent_memory") == expected and conf["memory_write_kinds"] == ["agent"]
        assert ("memory:save_memory" in allowed) is (agent != "fd:plain")  # narrowing is not a tool grant


@pytest.mark.parametrize("value", [0, 1, 4096, 7999])
def test_auto_compact_window_below_floor_is_rejected_with_a_note(tmp_path, monkeypatch, value):
    from ziro.core.agent_profiles import get_subagent_profile
    from ziro.plugins import discovery

    agents = {"tiny": f"---\nname: tiny\ntools: Read\nautoCompactWindow: {value}\n---\nT\n"}
    _load(tmp_path, monkeypatch, agents, trusted=True)
    assert get_subagent_profile("fd:tiny").auto_compact_window is None
    notes = [n for p in discovery._surface_plugins() for n in p.import_errors]
    assert any("autoCompactWindow" in n and "8000" in n for n in notes)
    assert all(n.isascii() for n in notes)


def test_auto_compact_window_floor_accepts_8000():
    from ziro.skills.frontmatter import parse_agent_frontmatter

    assert parse_agent_frontmatter({"autoCompactWindow": 8000}).auto_compact_window == 8000
    assert parse_agent_frontmatter({"autoCompactWindow": 7999}).auto_compact_window is None


@pytest.mark.parametrize("looked_up,cap,expected", [
    (200000, 50000, 50000), (200000, 10**12, 200000), (None, 10**12, 128000), (30000, 50000, 30000)])
def test_auto_compact_window_only_lowers_the_window(monkeypatch, looked_up, cap, expected):
    from ziro.compaction.models import CompactionConfig
    from ziro.compaction.window import resolve_context_window

    monkeypatch.setattr("ziro.compaction.window._lookup_openrouter_window", lambda model, provider=None: looked_up)
    cfg = CompactionConfig(default_context_window=128000)
    assert resolve_context_window("m", cfg.model_copy(update={"window_cap": cap})) == expected
    assert resolve_context_window("m", cfg) == (looked_up or 128000)


def test_profile_window_is_a_cap_not_an_override(tmp_path, monkeypatch):
    from ziro.compaction.window import resolve_context_window
    from ziro.core.agent_profiles import get_subagent_profile

    monkeypatch.setattr("ziro.compaction.window._lookup_openrouter_window", lambda model, provider=None: 20000)
    _load(tmp_path, monkeypatch, AGENTS, trusted=True)
    assert resolve_context_window("m", get_subagent_profile("fd:keeper").load_compaction_config()) == 20000


async def _spawn_depth2(tmp_path, monkeypatch, agent, cfg):
    import ziro.state.threads_index as ti
    from ziro.subagents import orchestrator

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    if not (tmp_path / "plugins").exists():
        _load(tmp_path, monkeypatch, AGENTS, trusted=True)
    orchestrator.reset_subagent_cache()
    graph = _Graph()
    monkeypatch.setattr(orchestrator, "build_graph", lambda *a, **k: graph)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())
    await run_subagent(agent, "go", state={}, config=cfg, spawn_ctx=_ctx(), policy=SpawnPolicy(max_depth=3))
    return graph.calls[0][1]["configurable"]


async def test_grandchild_keeps_the_parents_memory_narrowing(tmp_path, monkeypatch):
    parent_cfg = {"configurable": {**CFG["configurable"], "subagent_depth": 1, "agent_memory": "user",
                                   "workspace": str(tmp_path)}}
    conf = await _spawn_depth2(tmp_path, monkeypatch, "fd:plain", parent_cfg)
    assert conf["agent_memory"] == "user"
    kinds = [s.kind for s in resolve_scopes({"configurable": conf}, _Profile(), MemoryConfig())]
    assert kinds == ["agent"]
    own = await _spawn_depth2(tmp_path, monkeypatch, "fd:local", parent_cfg)
    assert own["agent_memory"] == "project"  # the child's own value wins


async def test_plugin_agent_without_memory_sees_only_its_agent_scope(tmp_path, monkeypatch):
    cfg = {"configurable": {**CFG["configurable"], "workspace": str(tmp_path)}}
    conf = await _spawn_depth2(tmp_path, monkeypatch, "fd:plain", cfg)
    assert conf["agent_memory"] == "project"
    kinds = [s.kind for s in resolve_scopes({"configurable": conf}, _Profile(), MemoryConfig())]
    assert kinds == ["agent"]  # the memory tools never see user: or project: ids


async def test_untrusted_plugin_agent_without_memory_gets_no_user_index():
    from types import SimpleNamespace

    from ziro.context.providers import MemoryContextProvider

    seen: list = []

    class _Memory:
        async def index(self, scopes, budget):
            seen.append([s.kind for s in scopes])
            return SimpleNamespace(entries=[], version="v")

    def turn(owner):
        profile = SimpleNamespace(plugin_owner=owner, agent_id="fd:x", load_memory_config=lambda: MemoryConfig())
        return SimpleNamespace(profile=profile, config={"configurable": {"user_id": "u", "agent_id": "fd:x"}})

    provider = MemoryContextProvider(_Memory())
    await provider.snapshot(turn("local/fd"))
    await provider.snapshot(turn(None))
    assert seen[0] == ["agent"] and "user" in seen[1]


def test_dotted_agent_id_is_a_valid_memory_namespace():
    from langgraph.store.memory import InMemoryStore

    from ziro.memory.provider import Scope
    from ziro.memory.ziro_provider import agent_layers

    layers = agent_layers(Scope(kind="agent", user_id="u", id="my.plugin:helper", workspace=None), MemoryConfig())
    assert layers == [("memory", "u", "my_plugin:helper")]
    InMemoryStore().put(layers[0], "k", {"v": 1})  # langgraph rejects "." in a label


def _preload_env(tmp_path, monkeypatch, own):
    from ziro.core.agent_profiles import get_subagent_profile
    from ziro.sources.skills import SkillLibrary

    agents = {"helper": "---\nname: helper\nskills: [lint]\n---\nH\n"}
    d = _load(tmp_path, monkeypatch, agents, trusted=True)
    if own:
        (d / "skills" / "lint").mkdir(parents=True)
        (d / "skills" / "lint" / "SKILL.md").write_text("---\nname: lint\n---\nOWN LINT\n", encoding="utf-8")

    class _Lib(SkillLibrary):
        max_file_bytes = 10_000
        def __init__(self):
            pass

        def read(self, skill_id, rel_path):
            return "---\nname: lint\n---\nMERGED LINT\n"

    return get_subagent_profile("fd:helper"), _Lib()


def test_preload_prefers_the_agents_own_plugin_skill(tmp_path, monkeypatch):
    from ziro.subagents.orchestrator import _preloaded_task

    profile, lib = _preload_env(tmp_path, monkeypatch, own=True)
    out = _preloaded_task("task", profile, lib)
    assert "OWN LINT" in out and "MERGED LINT" not in out


def test_preload_falls_back_to_the_merged_library(tmp_path, monkeypatch):
    from ziro.subagents.orchestrator import _preloaded_task

    profile, lib = _preload_env(tmp_path, monkeypatch, own=False)
    assert "MERGED LINT" in _preloaded_task("task", profile, lib)


async def test_child_gets_its_own_time_window_only_under_a_budget(tmp_path, monkeypatch):
    monkeypatch.delenv("ZIRO_TIME_BUDGET", raising=False)
    assert "time_window" not in await _spawn_depth2(tmp_path, monkeypatch, "fd:plain", CFG)
    monkeypatch.setenv("ZIRO_TIME_BUDGET", "3000")
    conf = await _spawn_depth2(tmp_path, monkeypatch, "fd:plain", CFG)
    assert conf["time_window"][1] == SpawnPolicy().timeout_s
