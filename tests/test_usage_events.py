"""Model usage at the SDK boundary."""
import ast
import dataclasses
import functools
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from tests.usage_gateway import gateway
from ziro import AgentSpec, create_agent
from ziro.llm.registry import build_adapter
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


def _origins(events):
    return [(e.thread_id, e.root_thread, e.kind) for e in events]


@pytest.mark.parametrize("job", [False, True])
async def test_nested_subagent_and_failover(gateway, monkeypatch, job):
    import json
    import httpx

    from ziro.spec import ToolConfig
    from ziro.subagents.models import SpawnPolicy

    events, wrong = [], []
    spawn = ToolConfig(core=("subagent:spawn_subagent",))
    policy = SpawnPolicy(max_depth=2, model_defaults={
        "child": {"openrouter": {"model": ["broken", "child-model"]}},
    })
    children = [AgentSpec(name="child", tools=spawn, subagents=policy, on_usage=wrong.append),
                AgentSpec(name="leaf", llm="leaf-model", on_usage=wrong.append)]
    original = gateway.respond
    attempted = []

    def respond(request):
        body = json.loads(request.content)
        model = body["model"]
        attempted.append(model)
        if model == "broken":
            return httpx.Response(400, json={"error": {"message": "unavailable"}})
        response = original(request)
        target = {"root-model": "child", "child-model": "leaf"}.get(model)
        if target and attempted.count(model) == 1:
            result = response.json()
            call = {"name": "spawn_subagent", "arguments": json.dumps({"agent_id": target, "task": "go"})}
            result["choices"][0].update(finish_reason="tool_calls", message={
                "role": "assistant", "tool_calls": [{"type": "function", "id": target, "function": call}]})
            return httpx.Response(200, json=result)
        return response

    monkeypatch.setattr(gateway, "respond", respond)
    async with _agent(llm="root-model", tools=spawn, agents=children, subagents=policy,
                      on_usage=events.append) as agent:
        if job:
            job_id = await agent.asubmit("go")
            await agent._pool.drain()
            root = agent.job(job_id).thread_id
            assert root.startswith("job::")
        else:
            root = "T"
            await _invoke(agent.as_runnable(), root)
    assert attempted == ["root-model", "broken", "child-model", "leaf-model", "child-model", "root-model"]
    assert not wrong
    assert [e.model for e in events] == [m for m in attempted if m != "broken"]
    child, leaf = events[1].thread_id, events[2].thread_id
    assert child.startswith(root + "::sub::child::") and child.endswith("::m1")
    assert leaf.startswith(child + "::sub::leaf::") and leaf.endswith("::m0")
    outer = (root, root, "background" if job else "chat")
    inner = (child, root, "subagent")
    assert _origins(events) == [outer, inner, (leaf, root, "subagent"), inner, outer]


async def test_agent_inside_a_host_graph(gateway):
    from langgraph.graph import MessagesState, StateGraph

    events = []
    async with _agent(llm="m", on_usage=events.append) as agent:
        async def run(state):
            return {"messages": [await agent.achat("hi")]}

        graph = StateGraph(MessagesState)
        graph.add_node("agent", run)
        graph.set_entry_point("agent")
        await _invoke(graph.compile(), "host")
    assert _origins(events) == [("T", "T", "chat")]
    assert len(gateway.requests) == 1


async def test_langgraph_implicit_stream_reports_once(gateway):
    events = []
    gateway.costs = (0.0, 0.012)
    async with _agent(llm="m", on_usage=events.append) as agent:
        async for _ in agent.as_runnable().astream(
            {"messages": [HumanMessage("hi")]},
            {"configurable": {"thread_id": "T", "user_id": "alice", "agent_id": "custom"}},
            stream_mode="messages",
        ):
            pass
    assert len(gateway.requests) == 1 and gateway.requests[0]["stream"]
    assert _origins(events) == [("T", "T", "chat")]
    assert events[0].cost_usd == 0.012


@pytest.fixture
def fixed_session(monkeypatch):
    # Calls without a routing id get a fresh random fallback for every adapter.
    uuid = MagicMock()
    uuid.uuid4.return_value.hex = "fixed"
    monkeypatch.setattr("ziro.llm.providers.openai.adapter.uuid", uuid)


async def test_title_and_side_question(gateway, monkeypatch, fixed_session):
    from ziro.core.thread_titles import maybe_title_thread
    from ziro.runtime.side import side_question

    events = []
    async with _agent(llm="m", on_usage=events.append) as agent:
        await agent.achat("hi")
        runner = agent._ensure_runner()
        await side_question("T", "why?", prior=[], checkpointer=runner._checkpointer,
                            llm=runner._build_llm(), profile=runner.profile, registry=runner._registry,
                            config=runner._build_config(), model="m", provider="openrouter")
        monkeypatch.setattr("ziro.state.threads_index.load_index", lambda: {"T": {"title_source": "fallback"}})
        monkeypatch.setattr("ziro.state.threads_index.set_title", lambda *_: None)
        for listener in (None, events.append):
            await maybe_title_thread("T", runner.profile, "hi", "ok", provider="openai", on_usage=listener)
    assert _origins(events) == [("T", "T", "chat"), ("T", "T", "background"), ("T", "T", "background")]
    assert gateway.requests[-2]["prompt_cache_key"] == gateway.requests[-1]["prompt_cache_key"]


@pytest.mark.parametrize("run_async", [False, True])
def test_prompt_hook(gateway, tmp_path, run_async, monkeypatch, fixed_session):
    import threading

    from tests.test_hooks_cc_handlers import _spec
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HookEvent, HooksConfig, hook_context

    monkeypatch.setattr("ziro.plugins.discovery.active_ids_from_configurable", lambda _: {"cc/p"})
    event = HookEvent.post_turn
    spec = _spec(tmp_path, event, "Stop", {"type": "prompt", "prompt": "Judge: $ARGUMENTS", "async": run_async})
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[spec])))
    events = []
    done = threading.Event()

    def listener(usage):
        events.append(usage)
        done.set()

    ctx = hook_context(event, {"configurable": {"provider": "openai", "thread_id": "T"}})
    if not run_async:
        runner.run(event, ctx)
    runner.on_usage = listener
    runner.run(event, ctx)
    assert done.wait(timeout=5)
    if not run_async:
        assert gateway.requests[-2]["prompt_cache_key"] == gateway.requests[-1]["prompt_cache_key"]
    assert _origins(events) == [("T", "T", "background")]


@pytest.mark.parametrize("count", [1, 2])
async def test_judge_including_mid_turn_steer(gateway, count):
    from ziro.guardrails.models import BackendConfig, PolicyConfig, PolicyRule
    from ziro.queue.session import SessionQueue

    events = []
    backends = {f"j{i}": BackendConfig(model=f"judge-{i}") for i in range(count)}
    rules = [PolicyRule(name=n, description="rule", refusal_message="no", backend=n) for n in backends]
    policy = PolicyConfig(input_rules=rules, backends=backends)
    spec = AgentSpec(llm="m", guardrail_policy=policy, memory=InMemoryStore(), checkpointer=MemorySaver(),
                     on_usage=events.append)
    queue = SessionQueue()
    source = queue.begin_turn()
    queue.put("steer", "also")
    async with create_agent(spec=spec, user="alice") as agent:
        await agent.as_runnable().ainvoke({"messages": [HumanMessage("hi")]}, {
            "configurable": {"thread_id": "T", "user_id": "alice", "agent_id": "custom", "steer_source": source}})
    assert [e.provider for e in events] == ["guardrail"] * (2 * count) + ["openrouter"]
    assert _origins(events) == [("T", "T", "background")] * (2 * count) + [("T", "T", "chat")]


@pytest.mark.parametrize("callbacks", [False, True])
async def test_reflection_and_extraction(gateway, callbacks, fixed_session):
    from langchain_core.callbacks import BaseCallbackHandler
    from ziro.memory.extract import drain_extractions
    from ziro.memory.models import MemoryConfig, ModelRef

    events = []
    memory = MemoryConfig(enabled=True, extract=True, extract_every_k=1, reflect_every_k=1,
                          extract_model=ModelRef(model="facts", provider="openai"), reflect_model="reflect")
    for listener in (None, events.append):
        async with create_agent(user="alice", llm="m", memory=memory, checkpointer=MemorySaver(),
                                on_usage=listener) as agent:
            await agent.as_runnable().ainvoke({"messages": [HumanMessage("hi")]}, {
                "configurable": {"thread_id": "T", "user_id": "alice", "agent_id": "custom", "interactive": True},
                "callbacks": [BaseCallbackHandler()] if callbacks else []})
            await drain_extractions("T")
    first, second = [r["prompt_cache_key"] for r in gateway.requests if r["model"] == "facts"]
    assert first == second
    assert sorted(e.model for e in events) == ["facts", "m", "reflect"]
    assert _origins(events) == [("T", "T", "chat"), ("T", "T", "background"), ("T", "T", "background")]


@pytest.mark.parametrize("thread", ["T", "T::sub::child::1::m0"])
async def test_summary(gateway, thread):
    from langchain_core.messages import AIMessage
    from ziro.compaction.models import CompactionConfig

    from ziro.memory.models import MemoryConfig

    events = []
    cfg = CompactionConfig(enabled=True, absolute_trigger_cap=10, keep_recent_min=1, summary_model="summary")

    async with create_agent(user="alice", llm="m", memory=MemoryConfig(enabled=False), checkpointer=MemorySaver(),
                            compaction=cfg, on_usage=events.append) as agent:
        await agent.as_runnable().ainvoke(
            {"messages": [HumanMessage("long " * 5000), AIMessage("ok"), HumanMessage("hi")]},
            {"configurable": {"thread_id": thread, "user_id": "alice", "agent_id": "custom"}})
    assert [e.model for e in events] == ["summary", "m"]
    assert _origins(events) == [(thread, "T", kind) for kind in
                                (("background", "chat") if thread == "T" else ("subagent", "subagent"))]
