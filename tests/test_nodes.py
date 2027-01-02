import importlib
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.store.memory import InMemoryStore

from ziro.tools.registry import ToolRegistry


def _make_config(user_id="test_user"):
    return {"configurable": {"user_id": user_id}}


def _make_node(nodes_mod, tmp_path, agent_config=None, modes_config=None):
    """Build an agent_node with empty registry and no core/meta tools.

    Post multi-agent refactor, the persona comes from the agent *profile*'s
    agent_config.yaml (resolved under app/agents/<id>/), not the cwd. To exercise a
    custom system_prompt we pass an explicit default profile whose
    load_agent_config is overridden to return ``agent_config``.
    """
    from ziro.core.agent_profiles import get_agent_profile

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
        from ziro.core.agent_models import PersonaConfig

        persona = PersonaConfig(**agent_config)
        profile.load_agent_config = lambda: persona  # type: ignore[method-assign]
    return nodes_mod.make_agent_node(
        fake_llm, registry, [], [], store, profile=profile, modes_config=modes_config
    ), fake_llm


def test_agent_node_includes_custom_system_prompt(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    custom = "Always respond with exactly one sentence."

    import ziro.core.config as config
    importlib.reload(config)

    import ziro.graph.nodes as nodes_mod
    importlib.reload(nodes_mod)

    node, fake_llm = _make_node(nodes_mod, tmp_path, agent_config={"system_prompt": custom})
    state = {"messages": [HumanMessage(content="hello")], "active_tools": []}
    node(state, _make_config())

    call_args = fake_llm.invoke.call_args[0][0]
    system_msg = next(m for m in call_args if isinstance(m, SystemMessage))
    assert custom in system_msg.content


def test_agent_node_no_custom_prompt_uses_base_system(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    import ziro.core.config as config
    importlib.reload(config)

    import ziro.graph.nodes as nodes_mod
    importlib.reload(nodes_mod)

    node, fake_llm = _make_node(nodes_mod, tmp_path)
    state = {"messages": [HumanMessage(content="hello")], "active_tools": []}
    node(state, _make_config())

    call_args = fake_llm.invoke.call_args[0][0]
    system_msg = next(m for m in call_args if isinstance(m, SystemMessage))
    assert "autonomous generalist agent" in system_msg.content.lower()


def test_agent_node_binds_active_tools(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    import ziro.core.config as config
    importlib.reload(config)

    import ziro.graph.nodes as nodes_mod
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
# flavour-core (Phase C): memory keys on (user, flavour), falling back to
# agent_id when no flavour is in the config (subagents, legacy). Supersedes the
# N2 memory_scope/owner_agent mechanism (removed).
# --------------------------------------------------------------------------- #

async def test_agent_node_memory_key_flavour_beats_agent_id():
    from ziro.context.providers import MemoryContextProvider
    from ziro.context.types import TurnContext
    from ziro.memory.models import MemoryConfig
    from ziro.memory.provider import MemoryIndex

    class Profile:
        agent_id = "default"
        def load_memory_config(self): return MemoryConfig()
    class Memory:
        async def index(self, scopes, budget_tokens):
            assert scopes[-1].id == "chat"
            return MemoryIndex([], "v")
    await MemoryContextProvider(Memory()).snapshot(TurnContext(
        config={"configurable": {"user_id": "u1", "agent_id": "default", "flavour": "chat"}},
        profile=Profile(), user_message="hello", todos=[]))


async def test_agent_node_memory_key_falls_back_to_agent_id():
    from ziro.context.providers import MemoryContextProvider
    from ziro.context.types import TurnContext
    from ziro.memory.models import MemoryConfig
    from ziro.memory.provider import MemoryIndex

    class Profile:
        agent_id = "default"
        def load_memory_config(self): return MemoryConfig()
    class Memory:
        async def index(self, scopes, budget_tokens):
            assert scopes[-1].id == "scopeB"
            return MemoryIndex([], "v")
    await MemoryContextProvider(Memory()).snapshot(TurnContext(
        config={"configurable": {"user_id": "u1", "agent_id": "scopeB"}},
        profile=Profile(), user_message="hello", todos=[]))


async def test_save_memory_tool_memory_key_flavour_beats_agent_id(monkeypatch):
    """Same resolution at the save_memory tool site: flavour beats the live
    agent_id when both are present in the config."""
    from ziro.memory.models import MemoryConfig
    from ziro.memory.provider import Accepted
    from ziro.memory.tools import make_memory_tools
    from ziro.memory.ziro_provider import ZiroMemoryProvider

    store = InMemoryStore()
    recorded: dict = {}

    def fake_save(self, scope, draft, *, origin):
        recorded["scope"] = scope
        return Accepted("agent:key")

    monkeypatch.setattr(ZiroMemoryProvider, "save_sync", fake_save)

    tools = {t.name: t for t in make_memory_tools(ZiroMemoryProvider(store, MemoryConfig()))}
    out = await tools["save_memory"].ainvoke(
        {"content": "likes tea"},
        {"configurable": {"user_id": "u1", "agent_id": "default", "flavour": "chat"}},
    )

    assert recorded["scope"].id == "chat"
    assert out == "saved: agent:key"


async def test_save_memory_tool_memory_key_falls_back_to_agent_id(monkeypatch):
    """Backward compat: no flavour in config → save_memory still gets
    agent_id, exactly like today."""
    from ziro.memory.models import MemoryConfig
    from ziro.memory.provider import Accepted
    from ziro.memory.tools import make_memory_tools
    from ziro.memory.ziro_provider import ZiroMemoryProvider

    store = InMemoryStore()
    recorded: dict = {}

    def fake_save(self, scope, draft, *, origin):
        recorded["scope"] = scope
        return Accepted("agent:key")

    monkeypatch.setattr(ZiroMemoryProvider, "save_sync", fake_save)

    tools = {t.name: t for t in make_memory_tools(ZiroMemoryProvider(store, MemoryConfig()))}
    out = await tools["save_memory"].ainvoke(
        {"content": "likes tea"},
        {"configurable": {"user_id": "u1", "agent_id": "scopeB"}},
    )

    assert recorded["scope"].id == "scopeB"
    assert out == "saved: agent:key"


def test_agent_node_retries_returned_error_with_backoff(monkeypatch, tmp_path):
    """A provider can *return* a failure (finish_reason "error", nothing else) instead
    of raising, which the transport retry never sees. Backed-off re-calls rescue the turn."""
    from langchain_core.messages import AIMessage

    monkeypatch.chdir(tmp_path)
    import ziro.graph.nodes as nodes_mod

    slept: list[float] = []
    monkeypatch.setattr(nodes_mod.time, "sleep", slept.append)
    node, fake_llm = _make_node(nodes_mod, tmp_path)
    fake_llm.invoke.side_effect = [
        AIMessage(content="", response_metadata={"finish_reason": "error"}),
        AIMessage(content=""),
        AIMessage(content="real answer"),
    ]
    state = {"messages": [HumanMessage(content="hello")], "active_tools": []}
    out = node(state, _make_config())

    assert fake_llm.invoke.call_count == 3
    assert slept == list(nodes_mod._RETURNED_FAILURE_BACKOFF_S)
    assert out["messages"][-1].content == "real answer"
    fake_llm.context_window.assert_not_called()


def test_agent_node_does_not_retry_after_partial_stream(monkeypatch, tmp_path):
    """An error after some content streamed must not re-call: the user would see a
    second full answer under the truncated one."""
    from langchain_core.messages import AIMessage

    monkeypatch.chdir(tmp_path)
    import ziro.graph.nodes as nodes_mod

    monkeypatch.setattr(nodes_mod.time, "sleep", lambda _s: None)
    node, fake_llm = _make_node(nodes_mod, tmp_path)
    fake_llm.invoke.side_effect = [
        AIMessage(content="partial ans", response_metadata={"finish_reason": "error"}),
        AIMessage(content="second answer"),
    ]
    state = {"messages": [HumanMessage(content="hello")], "active_tools": []}
    node(state, _make_config())

    assert fake_llm.invoke.call_count == 1
    fake_llm.context_window.assert_not_called()


@pytest.mark.parametrize("window", [4096, 6300, None])
def test_empty_reply_explains_only_a_known_context_overflow(monkeypatch, tmp_path, window):
    import ziro.graph.nodes as nodes_mod
    from langchain_core.messages import AIMessage
    from ziro import compaction

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(nodes_mod.time, "sleep", lambda s: None)
    count = MagicMock(return_value=6300)
    monkeypatch.setattr(compaction, "count_request_tokens", count)
    node, llm = _make_node(nodes_mod, tmp_path, {"fallback_messages": ["ordinary fallback"]})
    llm.context_window.return_value = window
    llm.model = "gemma4:latest"
    llm.invoke.return_value = AIMessage(content="", response_metadata={"finish_reason": "stop"})
    state = {"messages": [HumanMessage(content="hello")], "active_tools": []}
    reply = node(state, _make_config())["messages"][-1]
    assert llm.invoke.call_count == 3
    assert reply.response_metadata == {"ziro_fallback": {"finish_reason": "stop"}}
    if window == 4096:
        sent = llm.invoke.call_args.args[0]
        count.assert_called_once_with(sent[0].content, 0, sent[1:], llm.model)
        assert "context is 4096 tokens" in reply.content and "request needs about 6300" in reply.content
    else:
        assert reply.content == "ordinary fallback"


def test_agent_node_falls_back_after_last_returned_error(monkeypatch, tmp_path):
    from langchain_core.messages import AIMessage

    monkeypatch.chdir(tmp_path)
    import ziro.graph.nodes as nodes_mod

    monkeypatch.setattr(nodes_mod.time, "sleep", lambda s: None)
    node, fake_llm = _make_node(nodes_mod, tmp_path)
    fake_llm.invoke.return_value = AIMessage(
        content="", response_metadata={"finish_reason": "error"}
    )
    state = {"messages": [HumanMessage(content="hello")], "active_tools": []}
    out = node(state, _make_config())

    assert fake_llm.invoke.call_count == 3
    assert out["messages"][-1].response_metadata["ziro_fallback"] == {"finish_reason": "error"}


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ([], "I encountered an error processing your request. Please try again."),
        ("", "I encountered an error processing your request. Please try again."),
        ("just one", "just one"),
        (["only"], "only"),
    ],
)
def test_agent_node_fallback_message_shapes(monkeypatch, tmp_path, configured, expected):
    from langchain_core.messages import AIMessage

    monkeypatch.chdir(tmp_path)
    import ziro.graph.nodes as nodes_mod

    monkeypatch.setattr(nodes_mod.time, "sleep", lambda s: None)
    node, fake_llm = _make_node(
        nodes_mod, tmp_path, agent_config={"fallback_messages": configured}
    )
    fake_llm.invoke.return_value = AIMessage(
        content="", response_metadata={"finish_reason": "error"}
    )
    out = node({"messages": [HumanMessage(content="hello")], "active_tools": []}, _make_config())

    assert out["messages"][-1].content == expected


def test_step_limit_notice_is_kept_out_of_the_model_input(monkeypatch, tmp_path):
    """The runner persists its step-limit notice as an AI message; a model that saw
    those in its own voice ended the next "continue" turn by writing another one
    (docs/planning/31). The notice stays in the thread but never reaches the LLM."""
    from langchain_core.messages import AIMessage

    monkeypatch.chdir(tmp_path)
    import ziro.graph.nodes as nodes_mod

    node, fake_llm = _make_node(nodes_mod, tmp_path)
    notice = AIMessage(content="I stopped at the step limit for one turn after 14 tool rounds",
                       id=f"{nodes_mod.STEP_LIMIT_NOTICE_PREFIX}abc")
    state = {"messages": [HumanMessage(content="fix all", id="h1"), notice,
                          HumanMessage(content="continue", id="h2")], "active_tools": []}
    node(state, _make_config())
    sent = fake_llm.invoke.call_args[0][0]
    assert not any("step limit" in str(m.content) for m in sent if not isinstance(m, SystemMessage))
    assert [m.content for m in sent if isinstance(m, HumanMessage)] == ["fix all", "continue"]
