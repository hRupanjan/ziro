import importlib
import yaml
from unittest.mock import MagicMock

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.store.memory import InMemoryStore

from app.tools.registry import ToolRegistry


def _make_config(user_id="test_user"):
    return {"configurable": {"user_id": user_id}}


def _make_node(nodes_mod, tmp_path):
    """Build an agent_node with empty registry and no core/meta tools."""
    store = InMemoryStore()
    fake_llm = MagicMock()
    fake_llm.bind_tools.return_value = fake_llm
    fake_llm.invoke.return_value = MagicMock(content="ok")
    registry = ToolRegistry()
    return nodes_mod.make_agent_node(fake_llm, registry, [], [], store), fake_llm


def test_agent_node_includes_custom_system_prompt(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    custom = "Always respond with exactly one sentence."
    (tmp_path / "agent_config.yaml").write_text(yaml.dump({"system_prompt": custom}))

    import app.core.config as config
    importlib.reload(config)

    import graph.nodes as nodes_mod
    importlib.reload(nodes_mod)

    node, fake_llm = _make_node(nodes_mod, tmp_path)
    state = {"messages": [HumanMessage(content="hello")], "active_tools": []}
    node(state, _make_config())

    call_args = fake_llm.invoke.call_args[0][0]
    system_msg = next(m for m in call_args if isinstance(m, SystemMessage))
    assert custom in system_msg.content


def test_agent_node_no_custom_prompt_uses_base_system(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    import app.core.config as config
    importlib.reload(config)

    import graph.nodes as nodes_mod
    importlib.reload(nodes_mod)

    node, fake_llm = _make_node(nodes_mod, tmp_path)
    state = {"messages": [HumanMessage(content="hello")], "active_tools": []}
    node(state, _make_config())

    call_args = fake_llm.invoke.call_args[0][0]
    system_msg = next(m for m in call_args if isinstance(m, SystemMessage))
    assert "helpful" in system_msg.content.lower()


def test_agent_node_binds_active_tools(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    import app.core.config as config
    importlib.reload(config)

    import graph.nodes as nodes_mod
    importlib.reload(nodes_mod)

    from langchain_core.tools import tool

    @tool
    def demo_tool(query: str) -> str:
        """Demo tool for testing."""
        return "result"

    store = InMemoryStore()
    fake_llm = MagicMock()
    fake_llm.bind_tools.return_value = fake_llm
    fake_llm.invoke.return_value = MagicMock(content="ok")

    registry = ToolRegistry()
    registry.register(demo_tool, "demo")

    node = nodes_mod.make_agent_node(fake_llm, registry, [], [], store)
    state = {"messages": [HumanMessage(content="hello")], "active_tools": ["demo:demo_tool"]}
    node(state, _make_config())

    bound_tools = fake_llm.bind_tools.call_args[0][0]
    assert any(t.name == "demo_tool" for t in bound_tools)
