"""Model usage at the SDK boundary."""
import ast
from pathlib import Path
from unittest.mock import MagicMock
import dataclasses
import functools
import subprocess
import sys

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from tests.usage_gateway import gateway
from ziro.llm.registry import build_adapter

from ziro import AgentSpec, create_agent
from ziro.usage import UsageEvent, default_usage_listener, set_default_usage_listener


def test_event_is_read_only():
    event = UsageEvent(10, None, None, "background", "p", "m", 2, None, None, 1, None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        event.model = "other"  # type: ignore[misc]


async def _async_listener(event):
    pass


class _AsyncListener:
    __call__ = staticmethod(_async_listener)


@pytest.mark.parametrize("bad", [_async_listener, functools.partial(_async_listener), _AsyncListener(), 42])
def test_bad_listeners_are_refused(bad):
    for install in (create_agent, AgentSpec):
        with pytest.raises(TypeError, match="on_usage"):
            install(on_usage=bad)
    with pytest.raises(TypeError, match="on_usage"):
        set_default_usage_listener(bad)
    with pytest.raises(TypeError, match="on_usage"):
        dataclasses.replace(AgentSpec(), on_usage=bad)


def test_spec_and_on_usage_together_are_refused():
    with pytest.raises(ValueError, match="spec"):
        create_agent(spec=AgentSpec(), on_usage=list().append)


def test_default_can_be_set_and_removed():
    listener = list().append
    set_default_usage_listener(listener)
    assert default_usage_listener() is listener
    set_default_usage_listener(None)
    assert default_usage_listener() is None


def test_usage_module_loads_no_langchain():
    subprocess.run([sys.executable, "-c",
                    "import sys, ziro.usage; assert 'langchain_core' not in sys.modules"], check=True)


def test_secret_store_never_travels_alone():
    core = Path(__file__).resolve().parents[1] / "packages/ziro-core/src/ziro"
    missing = []
    for path in core.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                names = {kw.arg for kw in node.keywords}
                if "secret_store" in names and "on_usage" not in names:
                    missing.append(f"{path.relative_to(core)}:{node.lineno}")
    assert not missing


def test_builders_pass_the_listener_on(monkeypatch):
    from ziro.compaction.models import CompactionConfig
    from ziro.core.config import get_llm, get_reflection_llm, get_summary_llm
    from ziro.graph.graph import _extraction_llm
    from ziro.hooks.cc import _prompt_llm
    from ziro.memory.models import MemoryConfig

    build = MagicMock()
    monkeypatch.setattr("ziro.llm.registry.build_adapter", build)
    listener = list().append
    profile = MagicMock(model="m", provider="openrouter")
    get_llm("m", provider="openrouter", on_usage=listener)
    get_summary_llm(CompactionConfig(), model="m", provider="openrouter", on_usage=listener)
    get_reflection_llm(MemoryConfig(), model="m", provider="openrouter", on_usage=listener)
    _prompt_llm("openrouter", on_usage=listener)
    _extraction_llm(profile, MemoryConfig(), None, None, on_usage=listener)
    assert [call.kwargs["on_usage"] for call in build.call_args_list] == [listener] * 5


def _agent(thread="T", **kwargs):
    return create_agent(user="alice", thread=thread, memory=InMemoryStore(), checkpointer=MemorySaver(),
                        **kwargs)


async def _invoke(graph, thread):
    return await graph.ainvoke({"messages": [HumanMessage("hi")]},
                        {"configurable": {"thread_id": thread, "user_id": "alice", "agent_id": "custom"}})


async def test_child_graph_cache_is_per_listener(gateway):
    from ziro.sources import SubagentLibrary
    from ziro.subagents.orchestrator import get_child_graph
    from ziro.tools.registry import ToolRegistry

    child = AgentSpec(name="helper", on_usage=pytest.fail)
    library = SubagentLibrary([], specs=(child,))
    store = InMemoryStore()

    def graph(listener):
        return get_child_graph("helper", set(), store=store, checkpointer=None, registry=ToolRegistry(),
                               provider="openrouter", model="m", subagents=library, on_usage=listener)

    a, b, fallback = [], [], []
    listener = a.append
    one, two, default = graph(listener), graph(b.append), graph(None)
    assert one is graph(listener) and one is not two and default is graph(None)
    set_default_usage_listener(fallback.append)
    for i, g in enumerate((one, two, one, default)):
        await _invoke(g, f"T{i}")
    assert [[event.thread_id for event in events] for events in [a, b, fallback]] == [["T0", "T2"], ["T1"], ["T3"]]


async def test_two_agents_share_a_host_adapter(gateway):
    a, b, fallback = [], [], []
    llm = build_adapter(None, model="m")
    async with _agent("A", llm=llm, on_usage=a.append) as one, _agent("B", llm=llm, on_usage=b.append) as two:
        set_default_usage_listener(fallback.append)
        for agent in (one, two, one):
            await agent.achat("hi")
    assert [[event.thread_id for event in events] for events in [a, b, fallback]] == [["A", "A"], ["B"], []]


async def test_as_runnable_and_late_default(gateway):
    explicit, fallback = [], []
    async with _agent(llm="m", on_usage=explicit.append) as one, _agent(llm="m") as two:
        first, second = one.as_runnable(), two.as_runnable()
        set_default_usage_listener(fallback.append)
        await _invoke(first, "one")
        await _invoke(second, "two")
    assert [e.thread_id for e in explicit] == ["one"]
    assert [e.thread_id for e in fallback] == ["two"]


async def test_host_job_reports_to_the_agent(gateway):
    events = []
    async with _agent(llm="m", on_usage=events.append) as agent:
        job_id = await agent.asubmit("hi")
        await agent._pool.drain()
        job = agent.job(job_id)
        assert job.result == "ok", job.error
    assert [e.thread_id for e in events] == [job.thread_id]


@pytest.mark.parametrize("host", ["openrouter.ai", "openrouter.ai.example.org"])
def test_judge_reports(gateway, host):
    from ziro.guardrails.backends import make_backend
    from ziro.guardrails.models import BackendConfig

    events = []
    cfg = BackendConfig(model="judge", base_url=f"https://{host}/v1")
    decision = make_backend(cfg, on_usage=events.append).invoke("hi")
    assert decision.allowed, decision.reason
    event, = events
    assert (event.provider, event.model) == ("guardrail", "judge")
    assert event.cost_usd == (0.012 if host == "openrouter.ai" else None)
