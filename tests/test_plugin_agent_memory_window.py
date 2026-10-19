# tests/test_plugin_agent_memory_window.py
"""D99: plugin agent autoCompactWindow sets the child's compaction window; memory gives agent-scoped memory tools."""
import dataclasses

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
    for agent, expected in (("fd:keeper", "user"), ("fd:local", "project"), ("fd:plain", None)):
        await run_subagent(agent, "go", state={}, config=CFG, spawn_ctx=ctx, policy=SpawnPolicy())
        allowed, graph = seen[-1]
        conf = graph.calls[0][1]["configurable"]
        assert conf.get("agent_memory") == expected and conf["memory_write_kinds"] == ["agent"]
        assert ("memory:save_memory" in allowed) is (expected is not None)
