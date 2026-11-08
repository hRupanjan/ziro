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
