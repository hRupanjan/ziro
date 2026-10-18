from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore


def _graph():
    from ziro.graph.graph import build_graph
    from ziro.memory.models import MemoryConfig
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage("ok")
    profile = SpecProfile(AgentSpec(memory=MemoryConfig()))
    return build_graph(llm, InMemoryStore(), MemorySaver(), profile=profile), llm


async def test_system_prompt_static_and_context_sent_with_request():
    graph, llm = _graph()
    cfg = {"configurable": {"thread_id": "context", "user_id": "u1", "agent_id": "custom"}}
    await graph.ainvoke({"messages": [HumanMessage("first")]}, cfg)
    first = llm.invoke.call_args[0][0]
    system1 = next(m.content for m in first if isinstance(m, SystemMessage))
    await graph.ainvoke({"messages": [HumanMessage("second")], "todos": [{"id":"t", "content":"Do it", "status":"in_progress"}]}, cfg)
    second = llm.invoke.call_args[0][0]
    system2 = next(m.content for m in second if isinstance(m, SystemMessage))
    assert system1 == system2 and "Do it" not in system2
    assert "## Current task plan" in second[-1].content
    assert second[-1].content.count("<ziro-context>") == 1


def test_graph_accepts_spec_duck_type_without_context_attribute():
    from types import SimpleNamespace

    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    profile = SpecProfile(AgentSpec())
    spec = profile.spec
    profile.spec = SimpleNamespace(**{name: getattr(spec, name) for name in spec.__dataclass_fields__ if name != "context"})
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage("ok")
    build_graph(llm, InMemoryStore(), MemorySaver(), profile=profile)


def test_summarizer_drops_context_messages():
    from ziro.compaction.summarizer import _render_transcript
    from ziro.context.render import context_message
    text = _render_transcript([HumanMessage("q"), context_message("## Memory\nSECRET", "full"), AIMessage("a")])
    assert "SECRET" not in text and "User: q" in text
