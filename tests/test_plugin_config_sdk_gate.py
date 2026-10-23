"""SDK embedding hermeticity — Agent.graph / as_runnable() must pre-bind
plugin_gate at build so a host cannot omit it (final-review Finding 2).

Before the fix, ``build_graph(...)`` was returned/exposed with no
``configurable["plugin_gate"]`` bound, so a host embedding the graph (the
documented ``as_runnable()`` path) never supplied it either — the two runtime
seams that read the gate via ``active_ids_from_configurable``
(``ziro.rag.retriever`` for skills, ``ziro.subagents.tool`` for subagents)
would then treat every installed plugin as active, even for a
``create_agent()`` default (no ``plugins=``) whose ``SpecProfile`` resolves to
``PluginConfig(enabled=False)``.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables.config import merge_configs
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.spec import PluginConfig


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    """Keep the thread-titles/threads-index writes an opened session triggers
    off the dev checkout (mirrors tests/test_runner_injection.py)."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


@pytest.fixture(autouse=True)
def _no_heavy_warmup(monkeypatch):
    """Keep the embeddings model + tool index off the test path (mirrors
    tests/test_runner_injection.py)."""
    from ziro.core.embeddings import EmbeddingsProvider

    monkeypatch.setattr(EmbeddingsProvider, "start_warming", lambda self: None)


def _fake_llm():
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    return llm


def _make_agent(**plugin_kwargs):
    """A real create_agent() (the documented embedding path), with injected
    llm/store/checkpointer so the build stays fast and hermetic — same recipe
    as tests/test_runner_injection.py's end-to-end injection test."""
    from ziro.agent import create_agent

    return create_agent(
        llm=_fake_llm(), memory=InMemoryStore(), checkpointer=MemorySaver(),
        user="alice", **plugin_kwargs,
    )


def test_as_runnable_carries_the_resolved_gate():
    agent = _make_agent()
    try:
        runnable = agent.as_runnable()
        gate = runnable.config["configurable"]["plugin_gate"]
        # SDK default-off: no plugins= kwarg → SpecProfile resolves enabled=False.
        assert gate == PluginConfig(enabled=False)
    finally:
        agent.close()


def test_as_runnable_carries_an_explicit_plugins_gate():
    agent = _make_agent(plugins=["cc/x"])
    try:
        runnable = agent.as_runnable()
        gate = runnable.config["configurable"]["plugin_gate"]
        assert gate == PluginConfig(enabled=True, allow=("cc/x",))
    finally:
        agent.close()


def test_graph_property_also_carries_the_resolved_gate():
    agent = _make_agent(plugins=["cc/x"])
    try:
        g = agent.graph
        gate = g.config["configurable"]["plugin_gate"]
        assert gate == PluginConfig(enabled=True, allow=("cc/x",))
    finally:
        agent.close()


def test_as_runnable_is_hermetic_even_with_a_genuinely_active_plugin(monkeypatch):
    """The real hermeticity proof (not a shape check): seed a plugin that is
    genuinely ACTIVE (installed, no thread override, default-on global state —
    the same non-vacuous setup tests/test_plugin_config_seams.py uses), then
    feed the REAL as_runnable()'s bound configurable straight into
    active_ids_from_configurable — the exact function the skills seam
    (ziro.rag.retriever) and the subagents seam (ziro.subagents.tool) call —
    and confirm a default (no plugins=) create_agent() yields an EMPTY set.
    This is the assertion that would have caught Finding 2."""
    import ziro.plugins.discovery as disc
    from ziro.plugins.models import Plugin

    disc._REGISTRY.add(Plugin(id="cc/x", name="x"))
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {})
    monkeypatch.setattr(disc, "load_enabled_state", lambda **_: {})

    # Sanity: with no gate at all, this thread genuinely sees cc/x as active.
    assert disc.effective_active_ids("host-thread") == {"cc/x"}

    agent = _make_agent()  # default: no plugins= → hermetic SDK behavior expected
    try:
        runnable = agent.as_runnable()
        configurable = dict(runnable.config["configurable"])
        configurable["thread_id"] = "host-thread"
        active = disc.active_ids_from_configurable(configurable)
        assert active == set()  # without the fix this would be {"cc/x"}
    finally:
        agent.close()


def test_host_supplied_configurable_merges_without_clobbering_the_gate():
    """A host embedding the runnable supplies thread_id/user_id/agent_id at
    invoke time. LangGraph's Pregel.invoke merges via
    langchain_core.runnables.config.merge_configs(self.config, call_config) —
    the exact function exercised here — so the host's keys must survive
    ALONGSIDE, not instead of, the pre-bound plugin_gate."""
    agent = _make_agent()
    try:
        runnable = agent.as_runnable()
        call_config = {"configurable": {"thread_id": "host-thread", "user_id": "host-user"}}
        merged = merge_configs(runnable.config, call_config)
        assert merged["configurable"]["thread_id"] == "host-thread"
        assert merged["configurable"]["user_id"] == "host-user"
        assert merged["configurable"]["plugin_gate"] == PluginConfig(enabled=False)
    finally:
        agent.close()


def test_as_runnable_passes_model_and_provider_to_build_graph(monkeypatch):
    """The graph's media filter needs the runner's resolved model/provider."""
    import ziro.graph.graph as graph_mod

    seen: dict = {}
    real = graph_mod.build_graph

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(graph_mod, "build_graph", spy)
    agent = _make_agent()
    try:
        agent.as_runnable()
        r = agent._ensure_runner()
        assert seen["model"] == r.active_model and seen["provider"] == r.active_provider
        assert seen["model"] is not None or seen["provider"] is not None
    finally:
        agent.close()
