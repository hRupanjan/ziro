import importlib
from unittest.mock import MagicMock

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.store.memory import InMemoryStore

from app.tools.registry import ToolRegistry


def _make_config(user_id="test_user"):
    return {"configurable": {"user_id": user_id}}


def _make_node(nodes_mod, tmp_path, agent_config=None):
    """Build an agent_node with empty registry and no core/meta tools.

    Post multi-agent refactor, the persona comes from the agent *profile*'s
    agent_config.yaml (resolved under app/agents/<id>/), not the cwd. To exercise a
    custom system_prompt we pass an explicit default profile whose
    load_agent_config is overridden to return ``agent_config``.
    """
    from app.core.agent_profiles import get_agent_profile

    store = InMemoryStore()
    fake_llm = MagicMock()
    fake_llm.bind_tools.return_value = fake_llm
    # agent_node wraps the bound model in transport retry (RunnableRetry via
    # with_retry) — keep object identity so .invoke lands on fake_llm, not a child mock.
    fake_llm.with_retry.return_value = fake_llm
    fake_llm.invoke.return_value = MagicMock(content="ok")
    registry = ToolRegistry()
    profile = get_agent_profile("default")
    if agent_config is not None:
        profile.load_agent_config = lambda: agent_config  # type: ignore[method-assign]
    return nodes_mod.make_agent_node(
        fake_llm, registry, [], [], store, profile=profile
    ), fake_llm


def test_agent_node_includes_custom_system_prompt(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    custom = "Always respond with exactly one sentence."

    import app.core.config as config
    importlib.reload(config)

    import app.graph.nodes as nodes_mod
    importlib.reload(nodes_mod)

    node, fake_llm = _make_node(nodes_mod, tmp_path, agent_config={"system_prompt": custom})
    state = {"messages": [HumanMessage(content="hello")], "active_tools": []}
    node(state, _make_config())

    call_args = fake_llm.invoke.call_args[0][0]
    system_msg = next(m for m in call_args if isinstance(m, SystemMessage))
    assert custom in system_msg.content


def test_agent_node_no_custom_prompt_uses_base_system(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    import app.core.config as config
    importlib.reload(config)

    import app.graph.nodes as nodes_mod
    importlib.reload(nodes_mod)

    node, fake_llm = _make_node(nodes_mod, tmp_path)
    state = {"messages": [HumanMessage(content="hello")], "active_tools": []}
    node(state, _make_config())

    call_args = fake_llm.invoke.call_args[0][0]
    system_msg = next(m for m in call_args if isinstance(m, SystemMessage))
    assert "autonomous generalist agent" in system_msg.content.lower()


def test_agent_node_binds_active_tools(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    import app.core.config as config
    importlib.reload(config)

    import app.graph.nodes as nodes_mod
    importlib.reload(nodes_mod)

    from langchain_core.tools import tool

    @tool
    def demo_tool(query: str) -> str:
        """Demo tool for testing."""
        return "result"

    store = InMemoryStore()
    fake_llm = MagicMock()
    fake_llm.bind_tools.return_value = fake_llm
    # agent_node wraps the bound model in transport retry (RunnableRetry via
    # with_retry) — keep object identity so .invoke lands on fake_llm, not a child mock.
    fake_llm.with_retry.return_value = fake_llm
    fake_llm.invoke.return_value = MagicMock(content="ok")

    registry = ToolRegistry()
    registry.register(demo_tool, "demo")

    node = nodes_mod.make_agent_node(fake_llm, registry, [], [], store)
    state = {"messages": [HumanMessage(content="hello")], "active_tools": ["demo:demo_tool"]}
    node(state, _make_config())

    bound_tools = fake_llm.bind_tools.call_args[0][0]
    assert any(t.name == "demo_tool" for t in bound_tools)


# --------------------------------------------------------------------------- #
# N2: memory_scope resolution (memory follows the conversation, not the live
# agent) — the load-bearing backward-compat site.
# --------------------------------------------------------------------------- #

def test_agent_node_memory_scope_beats_agent_id(monkeypatch, tmp_path):
    """A switched thread: config carries BOTH memory_scope (the thread's creating
    agent) and agent_id (the newly-switched-to live agent) — load_memories must
    be called with memory_scope."""
    monkeypatch.chdir(tmp_path)

    import app.core.config as config
    importlib.reload(config)

    import app.graph.nodes as nodes_mod
    importlib.reload(nodes_mod)

    node, _fake_llm = _make_node(nodes_mod, tmp_path)

    recorded: dict = {}

    def fake_load_memories(store, user_id, agent_id, top_n=None, cfg=None):
        recorded["agent_id"] = agent_id
        return []

    monkeypatch.setattr(nodes_mod, "load_memories", fake_load_memories)

    state = {"messages": [HumanMessage(content="hello")], "active_tools": []}
    node(
        state,
        {"configurable": {"user_id": "u1", "agent_id": "scopeB", "memory_scope": "scopeA"}},
    )

    assert recorded["agent_id"] == "scopeA"


def test_agent_node_memory_scope_falls_back_to_agent_id(monkeypatch, tmp_path):
    """Backward compat: no memory_scope in config (pre-N2 shape, or a thread
    never switched) → load_memories still gets agent_id, exactly like today."""
    monkeypatch.chdir(tmp_path)

    import app.core.config as config
    importlib.reload(config)

    import app.graph.nodes as nodes_mod
    importlib.reload(nodes_mod)

    node, _fake_llm = _make_node(nodes_mod, tmp_path)

    recorded: dict = {}

    def fake_load_memories(store, user_id, agent_id, top_n=None, cfg=None):
        recorded["agent_id"] = agent_id
        return []

    monkeypatch.setattr(nodes_mod, "load_memories", fake_load_memories)

    state = {"messages": [HumanMessage(content="hello")], "active_tools": []}
    node(state, {"configurable": {"user_id": "u1", "agent_id": "scopeB"}})

    assert recorded["agent_id"] == "scopeB"


def test_save_memory_tool_memory_scope_beats_agent_id(monkeypatch):
    """Same resolution at the save_memory tool site: memory_scope beats the
    live agent_id when both are present in the config."""
    import app.graph.nodes as nodes_mod

    store = InMemoryStore()
    recorded: dict = {}

    def fake_save_memory(store, user_id, content, agent_id, cfg=None):
        recorded["agent_id"] = agent_id

    monkeypatch.setattr(nodes_mod, "_save_memory", fake_save_memory)

    (save_memory_tool,) = nodes_mod.make_memory_tools(store)
    save_memory_tool.invoke(
        {"content": "likes tea"},
        config={"configurable": {"user_id": "u1", "agent_id": "scopeB", "memory_scope": "scopeA"}},
    )

    assert recorded["agent_id"] == "scopeA"


def test_save_memory_tool_memory_scope_falls_back_to_agent_id(monkeypatch):
    """Backward compat: no memory_scope in config → save_memory still gets
    agent_id, exactly like today."""
    import app.graph.nodes as nodes_mod

    store = InMemoryStore()
    recorded: dict = {}

    def fake_save_memory(store, user_id, content, agent_id, cfg=None):
        recorded["agent_id"] = agent_id

    monkeypatch.setattr(nodes_mod, "_save_memory", fake_save_memory)

    (save_memory_tool,) = nodes_mod.make_memory_tools(store)
    save_memory_tool.invoke(
        {"content": "likes tea"},
        config={"configurable": {"user_id": "u1", "agent_id": "scopeB"}},
    )

    assert recorded["agent_id"] == "scopeB"
