import importlib
import yaml
from unittest.mock import MagicMock

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.store.memory import InMemoryStore


def _make_config(user_id="test_user"):
    return {"configurable": {"user_id": user_id}}


def test_agent_node_includes_custom_system_prompt(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    custom = "Always respond with exactly one sentence."
    (tmp_path / "agent_config.yaml").write_text(yaml.dump({"system_prompt": custom}))

    import config
    importlib.reload(config)

    import agent.nodes as nodes_mod
    importlib.reload(nodes_mod)

    store = InMemoryStore()
    fake_llm = MagicMock()
    fake_llm.invoke.return_value = MagicMock(content="ok")

    node = nodes_mod.make_agent_node(fake_llm, store)
    state = {"messages": [HumanMessage(content="hello")]}
    node(state, _make_config())

    call_args = fake_llm.invoke.call_args[0][0]
    system_msg = next(m for m in call_args if isinstance(m, SystemMessage))
    assert custom in system_msg.content


def test_agent_node_no_custom_prompt_uses_base_system(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # no agent_config.yaml

    import config
    importlib.reload(config)

    import agent.nodes as nodes_mod
    importlib.reload(nodes_mod)

    store = InMemoryStore()
    fake_llm = MagicMock()
    fake_llm.invoke.return_value = MagicMock(content="ok")

    node = nodes_mod.make_agent_node(fake_llm, store)
    state = {"messages": [HumanMessage(content="hello")]}
    node(state, _make_config())

    call_args = fake_llm.invoke.call_args[0][0]
    system_msg = next(m for m in call_args if isinstance(m, SystemMessage))
    assert "helpful" in system_msg.content.lower()
