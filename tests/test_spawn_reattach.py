"""F45 phase 2: a spawn call that runs again attaches to its child instead of starting another."""

from __future__ import annotations

import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.store.memory import InMemoryStore

import ziro.subagents.orchestrator as orch
from ziro.graph.journal import INTERRUPTED, REATTACH_TOOLS
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext
from ziro.tools.registry import ToolRegistry
from tests.test_recovery import _Saver, _profile, _record
from tests.test_tool_call_journal import CFG, Crash, _env, _graph, _results  # noqa: F401  (_env is a fixture)

CALL = {"ai": "ai1", "pos": 0, "index": 0, "background": False}


@pytest.fixture(autouse=True)
def _workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    orch.reset_subagent_cache()
    orch._RUN_FUTURES.clear()


class _Child:
    """A child graph that counts its starts and waits for the test to let it finish."""

    def __init__(self) -> None:
        self.starts: list[str] = []
        self.gate = asyncio.Event()

    async def aget_state(self, _config):
        from types import SimpleNamespace

        return SimpleNamespace(metadata={"step": 0}, values={})

    async def ainvoke(self, _input, config, **_kw):
        self.starts.append(config["configurable"]["thread_id"])
        await self.gate.wait()
        return {"messages": [HumanMessage("go"), AIMessage("child says hi")]}


def _setup(tmp_path, monkeypatch) -> tuple[SpawnContext, _Child]:
    child = _Child()
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _id: _profile())
    monkeypatch.setattr(orch, "get_child_graph", lambda *_a, **_k: child)
    ctx = SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=_Saver(tmp_path / "checkpoints.db"),
                       registry=ToolRegistry())
    return ctx, child


def _config(call=CALL):
    return {"configurable": {"thread_id": "root", "user_id": "u", "agent_id": "default", "_spawn_call": call}}


async def _started(child: _Child, n: int = 1) -> None:
    while len(child.starts) < n:
        await asyncio.sleep(0.01)


def test_started_spawn_call_runs_again_instead_of_interrupted(monkeypatch):
    """The tool node: a spawn call cut off mid-run is run again (to attach); any other call is reported interrupted."""
    async def go(reattach: bool):
        graph, _, ran = _graph("wipe", crash=[True])
        monkeypatch.setattr("ziro.graph.nodes.REATTACH_TOOLS", frozenset({"custom:wipe"}) if reattach else REATTACH_TOOLS)
        with pytest.raises(Crash):
            await graph.ainvoke({"messages": [HumanMessage("go")]}, CFG)
        return await graph.ainvoke(None, CFG), ran

    out, ran = asyncio.run(go(False))
    assert _results(out)["c2"].content == INTERRUPTED and ran == ["deploy", "wipe"]
    out, ran = asyncio.run(go(True))
    assert _results(out)["c2"].content == "wiped" and ran == ["deploy", "wipe", "wipe"]


async def test_cut_off_spawn_reattaches_without_second_child(tmp_path, monkeypatch):
    ctx, child = _setup(tmp_path, monkeypatch)
    first = asyncio.create_task(orch.run_subagent("tester", "go", state={}, config=_config(), spawn_ctx=ctx,
                                                  policy=SpawnPolicy()))
    await _started(child)
    again = asyncio.create_task(orch.run_subagent("tester", "go", state={}, config=_config(), spawn_ctx=ctx,
                                                  policy=SpawnPolicy()))
    await asyncio.sleep(0.2)  # the second call finds the running record and the first's registry entry
    child.gate.set()
    a, b = await asyncio.wait_for(asyncio.gather(first, again), 10)
    assert len(child.starts) == 1 and a == b and a.status == "completed"
    rows = await ctx.checkpointer.spawn_records.running_for_root("root", _record()["data_dir"], "u")
    assert rows == []  # one record, finished


async def test_done_record_returns_result(tmp_path, monkeypatch):
    ctx, child = _setup(tmp_path, monkeypatch)
    child.gate.set()
    first = await orch.run_subagent("tester", "go", state={}, config=_config(), spawn_ctx=ctx, policy=SpawnPolicy())
    assert first.summary == "child says hi"
    again = await orch.run_subagent("tester", "go", state={}, config=_config(), spawn_ctx=ctx, policy=SpawnPolicy())
    assert again == first and len(child.starts) == 1  # the saved result came back; no second child ran
    saved = await ctx.checkpointer.spawn_records.find_by_call("root", "ai1", 0, 0)
    assert saved is not None and saved["status"] == "done"


async def test_dispatch_reattaches_each_task(tmp_path, monkeypatch):
    ctx, child = _setup(tmp_path, monkeypatch)
    tasks = [{"agent_id": "tester", "task": "a"}, {"agent_id": "tester", "task": "b"}]
    run = lambda: orch.run_subagents(tasks, state={}, config=_config(), spawn_ctx=ctx, policy=SpawnPolicy())  # noqa: E731
    first = asyncio.create_task(run())
    await _started(child, 2)
    again = asyncio.create_task(run())  # the same dispatch call runs again: each task attaches to its own child
    await asyncio.sleep(0.2)
    child.gate.set()
    a, b = await asyncio.wait_for(asyncio.gather(first, again), 10)
    assert len(child.starts) == 2 and a == b and len({r.run_id for r in a}) == 2
    assert [(await ctx.checkpointer.spawn_records.find_by_call("root", "ai1", 0, i))["status"] for i in (0, 1)] == ["done"] * 2


async def test_registry_attach_when_recovery_drives(tmp_path, monkeypatch):
    ctx, child = _setup(tmp_path, monkeypatch)
    await ctx.checkpointer.spawn_records.put(_record())  # the dead process's child, its lease long expired
    driven = await orch.recover("root", spawn_ctx=ctx, policy=SpawnPolicy(), config=_config())
    assert driven == ["root::sub::tester::1-abc"] and orch._RUN_FUTURES.keys() == set(driven)
    await asyncio.wait_for(_started(child), 10)
    call = asyncio.create_task(orch.run_subagent("tester", "go", state={}, config=_config(), spawn_ctx=ctx,
                                                 policy=SpawnPolicy()))
    await asyncio.sleep(0.2)
    child.gate.set()
    result = await asyncio.wait_for(call, 10)
    assert len(child.starts) == 1 and result.summary == "child says hi"  # attached to recovery's run, started no other


async def test_record_keeps_every_child_config_key_but_the_live_ones(tmp_path, monkeypatch):
    from ziro.graph.approvals import LIVE_KEYS

    ctx, child = _setup(tmp_path, monkeypatch)
    seen: dict = {}
    real = child.ainvoke

    async def spy(_input, config, **kw):
        seen.update(config["configurable"])
        return await real(_input, config, **kw)

    child.ainvoke = spy  # type: ignore[method-assign]
    child.gate.set()
    await orch.run_subagent("tester", "go", state={}, config=_config(), spawn_ctx=ctx, policy=SpawnPolicy())
    saved = await ctx.checkpointer.spawn_records.find_by_call("root", "ai1", 0, 0)
    assert saved is not None and set(saved["configurable"]) == set(seen) - LIVE_KEYS
    assert saved["configurable"]["root_thread"] == "root" and saved["depth"] == 1


def _real_child(tmp_path, monkeypatch, on_model_call):
    """A real child graph with a tool ``act``; ``on_model_call`` runs when the model is first asked."""
    from langchain_core.tools import tool
    from langgraph.checkpoint.memory import InMemorySaver

    from ziro.graph.graph import build_graph
    from ziro.permissions.models import PermissionPolicy
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, ToolConfig

    ran: list[str] = []

    @tool
    def act(target: str) -> str:
        """Do the thing."""
        ran.append(target)
        return "done"

    class Model:
        def bind_tools(self, *_a, **_k):
            return self

        def with_retry(self, *_a, **_k):
            return self

        def invoke(self, messages, *_a, **_k):
            from langchain_core.messages import ToolMessage

            if any(isinstance(m, ToolMessage) for m in messages):
                return AIMessage("finished")
            on_model_call()
            return AIMessage("", tool_calls=[{"name": "act", "args": {"target": "prod"}, "id": "c1", "type": "tool_call"}])

        async def ainvoke(self, messages, *_a, **_k):
            return self.invoke(messages)

    spec = AgentSpec(name="tester", tools=ToolConfig(core=(act,)), permissions=PermissionPolicy(default_action="allow"))
    graph = build_graph(Model(), InMemoryStore(), InMemorySaver(), profile=SpecProfile(spec))
    monkeypatch.setattr(orch, "get_subagent_profile", lambda _id: _profile())
    monkeypatch.setattr(orch, "get_child_graph", lambda *_a, **_k: graph)
    ctx = SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=_Saver(tmp_path / "checkpoints.db"),
                       registry=ToolRegistry())
    return ctx, ran


async def test_first_driver_whose_lease_was_taken_runs_no_more_tools(tmp_path, monkeypatch):
    """A process suspended past its lease wakes up: the child it was driving must not run its next tool."""
    from ziro.subagents import leases

    holder: dict = {}

    def suspended_and_taken():
        records = holder["ctx"].checkpointer.spawn_records
        keeper = leases.keeper_for(records)
        run_id = next(iter(orch._RUN_FUTURES))
        assert records.try_take(run_id, "another-process", dead_owner=keeper.owner_key)  # another process took it
        real_clock = leases._lease_clock
        monkeypatch.setattr(leases, "_lease_clock", lambda: real_clock() + 100)  # ... while this one slept

    ctx, ran = _real_child(tmp_path, monkeypatch, suspended_and_taken)
    holder["ctx"] = ctx
    result = await asyncio.wait_for(orch.run_subagent("tester", "go", state={}, config=_config(), spawn_ctx=ctx,
                                                      policy=SpawnPolicy()), 30)
    assert ran == []  # the tool never ran
    assert result.status == "error" and "took over" in result.summary
    saved = await ctx.checkpointer.spawn_records.find_by_call("root", "ai1", 0, 0)
    assert saved is not None and saved["owner"] == "another-process" and saved["status"] == "running"


async def test_child_is_not_started_without_its_record_and_lease(tmp_path, monkeypatch):
    ctx, child = _setup(tmp_path, monkeypatch)

    async def refuse(_record):
        raise OSError("database is locked")

    monkeypatch.setattr(ctx.checkpointer.spawn_records, "put", refuse)
    child.gate.set()
    result = await orch.run_subagent("tester", "go", state={}, config=_config(), spawn_ctx=ctx, policy=SpawnPolicy())
    assert child.starts == [] and result.status == "error"  # nothing unrecorded runs, so nothing can be lost
