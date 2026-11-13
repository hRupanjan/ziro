"""Spawn tools are core for the coder, and the subagent surface follows the config.

With ``subagents.enabled: false`` (the eval's no-subagents arm writes exactly this
user-layer file) the spawn tools are not bound and the prompt never mentions them;
in evals a prompt that still said "delegate" sent the model searching for
spawn_subagent instead."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.graph.nodes import gate_subagent_blocks

SPAWN = {"spawn_subagent", "dispatch_subagents"}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def _surface(agent_id: str) -> tuple[set[str], str]:
    """(bound tool names, system prompt) for one turn of ``agent_id``, built the way the
    runner builds it: local registry, then register_subagent_tools, then the graph."""
    import ziro.graph.graph as graph_mod
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.tools.bootstrap import build_local_registry, register_subagent_tools

    profile = get_agent_profile(agent_id)
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    nodes: list = []
    real_make = graph_mod.make_agent_node

    def spy(*a, **k):
        nodes.append(real_make(*a, **k))
        return nodes[-1]

    graph_mod.make_agent_node = spy
    try:
        store = InMemoryStore()
        registry = build_local_registry(store, profile=profile)
        register_subagent_tools(registry, MagicMock(), profile)
        graph_mod.build_graph(llm, store, MemorySaver(), registry=registry, profile=profile)
    finally:
        graph_mod.make_agent_node = real_make
    nodes[0]({"messages": [HumanMessage(content="hi")], "active_tools": []},
             {"configurable": {"thread_id": "t", "user_id": "u", "agent_id": agent_id}})
    system = next(m for m in llm.invoke.call_args[0][0] if isinstance(m, SystemMessage))
    return {t.name for t in llm.bind_tools.call_args[0][0]}, str(system.content)


@pytest.mark.parametrize("agent_id", ["coder", "default"])
def test_spawn_tools_are_core_and_the_prompt_says_so(home, agent_id):
    bound, prompt = _surface(agent_id)
    assert SPAWN <= bound
    assert "spawn_subagent" in prompt and "<!--" not in prompt


# Every shipped agent whose prompt talks about delegating. A new one belongs here.
DELEGATING = ["coder", "default", "architect", "product_manager", "analyst", "researcher", "writer"]
# Child ids as the prompts name them (backticked).
CHILDREN = ("planner", "scout", "reviewer", "fact_checker", "summarizer", "solver", "tester", "doc_writer", "reflector")


def test_every_agent_that_mentions_children_is_covered():
    """A prompt that names a child in backticks must be in DELEGATING, so its text is gated."""
    from ziro.core.agent_profiles import list_agent_profiles

    for profile in list_agent_profiles():
        cfg = profile.load_agent_config()
        text = f"{cfg.system_prompt or ''}\n{cfg.soul_prompt or ''}"
        if any(f"`{c}`" in text for c in CHILDREN):
            assert profile.agent_id in DELEGATING, profile.agent_id


@pytest.mark.parametrize("agent_id", DELEGATING)
def test_enabled_subagents_keep_the_delegation_text(home, agent_id):
    _bound, prompt = _surface(agent_id)
    assert any(f"`{c}`" in prompt for c in CHILDREN) and "<!--" not in prompt


@pytest.mark.parametrize("agent_id", DELEGATING)
def test_disabled_subagents_leave_no_tool_and_no_mention(home, agent_id):
    (home / "agents" / agent_id).mkdir(parents=True)
    (home / "agents" / agent_id / "settings.yaml").write_text("subagents:\n  enabled: false\n")
    bound, prompt = _surface(agent_id)
    assert not any("subagent" in n for n in bound)
    assert "spawn_subagent" not in prompt and "dispatch_subagents" not in prompt and "<!--" not in prompt
    assert not [c for c in CHILDREN if f"`{c}`" in prompt]


def test_gate_keeps_or_drops_only_the_marked_block():
    text = "a\n  <!-- if subagents -->\n  - delegate\n  <!-- end if -->\nb\n"
    assert gate_subagent_blocks(text, True) == "a\n  - delegate\nb\n"
    assert gate_subagent_blocks(text, False) == "a\nb\n"
    assert gate_subagent_blocks("no markers\n", False) == "no markers\n"
