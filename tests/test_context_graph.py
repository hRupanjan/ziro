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


def freeze(monkeypatch, when, tz):
    from ziro.context import env
    monkeypatch.setattr(env, "_now", lambda: when)
    monkeypatch.setenv("TZ", tz)


def _request(llm):
    return llm.invoke.call_args[0][0]


def _system(llm):
    return next(m.content for m in _request(llm) if isinstance(m, SystemMessage))


def _tz(hours, minutes=0):
    from datetime import timedelta, timezone
    return timezone(timedelta(hours=hours, minutes=minutes))


async def test_system_prompt_ends_with_env_block(monkeypatch):
    from datetime import datetime
    freeze(monkeypatch, datetime(2026, 10, 28, 9, 0, tzinfo=_tz(5, 30)), "Asia/Kolkata")
    graph, llm = _graph()
    await graph.ainvoke({"messages": [HumanMessage("hi")]}, {"configurable": {"thread_id": "env1", "user_id": "u1", "agent_id": "custom"}})
    system = _system(llm)
    assert "\n\n<env>\nWorking directory: " in system
    assert system.endswith("Today's date: 2026-10-28 (Wednesday)\nTimezone: Asia/Kolkata (UTC+05:30)\n</env>")


async def test_date_change_keeps_system_prompt_and_adds_one_note(monkeypatch):
    from datetime import datetime
    freeze(monkeypatch, datetime(2026, 10, 28, 9, 0, tzinfo=_tz(5, 30)), "Asia/Kolkata")
    graph, llm = _graph()
    cfg = {"configurable": {"thread_id": "env2", "user_id": "u1", "agent_id": "custom"}}
    await graph.ainvoke({"messages": [HumanMessage("1")]}, cfg)
    system1 = _system(llm)
    await graph.ainvoke({"messages": [HumanMessage("2")]}, cfg)
    assert _system(llm) == system1
    assert not any("Environment (changed)" in str(m.content) for m in _request(llm))
    freeze(monkeypatch, datetime(2026, 10, 29, 0, 10, tzinfo=_tz(5, 30)), "Asia/Kolkata")
    await graph.ainvoke({"messages": [HumanMessage("3")]}, cfg)
    assert _system(llm) == system1
    assert ("## Environment (changed)\nThe date has changed. Today's date is now 2026-10-29 (Thursday)."
            in _request(llm)[-1].content)
    await graph.ainvoke({"messages": [HumanMessage("4")]}, cfg)
    assert _system(llm) == system1
    assert sum("Environment (changed)" in str(m.content) for m in _request(llm)) == 1


async def test_tz_change_adds_one_tz_note(monkeypatch):
    from datetime import datetime
    freeze(monkeypatch, datetime(2026, 10, 28, 9, 0, tzinfo=_tz(5, 30)), "Asia/Kolkata")
    graph, llm = _graph()
    cfg = {"configurable": {"thread_id": "env3", "user_id": "u1", "agent_id": "custom"}}
    await graph.ainvoke({"messages": [HumanMessage("1")]}, cfg)
    system1 = _system(llm)
    freeze(monkeypatch, datetime(2026, 10, 28, 12, 0, tzinfo=_tz(9)), "Asia/Tokyo")
    await graph.ainvoke({"messages": [HumanMessage("2")]}, cfg)
    assert _system(llm) == system1
    assert "The timezone has changed. Timezone is now Asia/Tokyo (UTC+09:00)." in _request(llm)[-1].content


async def test_subagent_system_prompt_has_env():
    graph, llm = _graph()
    cfg = {"configurable": {"thread_id": "env4", "user_id": "u1", "agent_id": "custom", "subagent_depth": 1}}
    await graph.ainvoke({"messages": [HumanMessage("hi")]}, cfg)
    assert "<env>\n" in _system(llm)
