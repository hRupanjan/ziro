"""The tool-call journal: a call that ran is never run again when its round runs again."""

from __future__ import annotations

import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from ziro.graph.interrupts import InterruptRequest, InterruptResponse, resume_value
from ziro.graph.journal import INTERRUPTED, CallJournal, JournaledFailure, clear_thread, replay, thread_namespace
from ziro.permissions.models import PermissionPolicy
from ziro.tasks.reducer import ReplaceTodos


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))


class Crash(BaseException):
    """Stands in for the process dying: nothing in the graph catches it."""


CFG = {"configurable": {"thread_id": "t", "user_id": "u", "agent_id": "p"}}


def _graph(second: str, crash: list[bool]):
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec, ToolConfig

    ran: list[str] = []

    @tool
    def deploy(target: str) -> str:
        """Deploy."""
        ran.append("deploy")
        return "deployed"

    @tool
    def wipe(target: str) -> str:
        """Wipe a database."""
        ran.append("wipe")
        if crash and crash.pop():
            raise Crash
        return "wiped"

    @tool
    def confirm(question: str) -> str:
        """Ask the user mid-run."""
        from ziro.graph.interrupts import InterruptKind, raise_interrupt

        resp = raise_interrupt(InterruptRequest(kind=InterruptKind.HANDOFF, reason=question))
        ran.append(f"confirm:{resp.action}")
        return resp.action

    calls = [{"name": "deploy", "args": {"target": "prod"}, "id": "c1"},
             {"name": second, "args": {"target": "prod"} if second == "wipe" else {"question": "ok?"}, "id": "c2"}]

    class Model:
        def bind_tools(self, *a, **k):
            return self

        def with_retry(self, *a, **k):
            return self

        def invoke(self, msgs, *a, **k):
            return AIMessage("done") if any(isinstance(m, ToolMessage) for m in msgs) else AIMessage("", tool_calls=calls)

        async def ainvoke(self, msgs, *a, **k):
            return self.invoke(msgs)

    store = InMemoryStore()
    spec = AgentSpec(name="p", tools=ToolConfig(core=(deploy, wipe, confirm)),
                     permissions=PermissionPolicy(default_action="allow"))
    return build_graph(Model(), store, InMemorySaver(), profile=SpecProfile(spec)), store, ran


def _results(out) -> dict[str, ToolMessage]:
    return {m.tool_call_id: m for m in out["messages"] if isinstance(m, ToolMessage)}


def test_crash_mid_round_never_runs_a_call_twice():
    graph, store, ran = _graph("wipe", crash=[True])

    async def go():
        with pytest.raises(Crash):
            await graph.ainvoke({"messages": [HumanMessage("go")]}, CFG)
        assert (await graph.aget_state(CFG)).next == ("tools",)  # the round's results were lost
        return await graph.ainvoke(None, CFG)

    out = asyncio.run(go())
    assert ran == ["deploy", "wipe"]  # neither ran again
    res = _results(out)
    assert res["c1"].content == "deployed"
    assert res["c2"].content == INTERRUPTED and res["c2"].status == "error"
    assert out["messages"][-1].content == "done"


def test_a_pause_later_in_the_round_does_not_run_earlier_calls_again():
    graph, _, ran = _graph("confirm", crash=[])

    async def go():
        out = await graph.ainvoke({"messages": [HumanMessage("go")]}, CFG)
        ints = out["__interrupt__"]
        resume = {i.id: resume_value(InterruptRequest(**i.value), InterruptResponse(action="yes")) for i in ints}
        return await graph.ainvoke(Command(resume=resume), CFG)

    out = asyncio.run(go())
    assert ran == ["deploy", "confirm:yes"]
    assert _results(out)["c1"].content == "deployed"


def test_the_next_round_and_thread_delete_drop_the_rows():
    graph, store, _ = _graph("wipe", crash=[])
    asyncio.run(graph.ainvoke({"messages": [HumanMessage("go")]}, CFG))
    ns = thread_namespace("t")
    assert len(store.search(ns)) == 2  # kept until the thread's next round starts
    CallJournal.open(store, CFG, [HumanMessage("x"), AIMessage("", id="next")])
    assert store.search(ns) == []
    graph2, store2, _ = _graph("wipe", crash=[])
    asyncio.run(graph2.ainvoke({"messages": [HumanMessage("go")]}, CFG))
    clear_thread(store2, "t")
    assert store2.search(ns) == []


def test_results_round_trip_and_unsaveable_ones_stay_started():
    store = InMemoryStore()
    j = CallJournal.open(store, CFG, [AIMessage("", id="a1")])
    assert j is not None
    cmd = Command(update={"messages": [ToolMessage("ok", tool_call_id="c")], "todos": ReplaceTodos([{"id": "1"}])})
    j.finished("k1", cmd)
    assert replay(j.entry("k1")) == cmd
    j.started("k2")
    j.finished("k2", object())  # cannot be saved and read back: the call stays "started"
    assert j.entry("k2")["state"] == "started"
    j.failed("k3", "boom")
    with pytest.raises(JournaledFailure, match="boom"):
        replay(j.entry("k3"))


def test_no_store_or_no_thread_means_no_journal():
    assert CallJournal.open(None, CFG, [AIMessage("")]) is None
    assert CallJournal.open(InMemoryStore(), {"configurable": {}}, [AIMessage("")]) is None
