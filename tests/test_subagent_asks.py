from __future__ import annotations

import asyncio
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from ziro.graph.approvals import ApprovalQueue, make_ask_human
from ziro.graph.approvals import consume
from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, WaitClock


def _request() -> InterruptRequest:
    return InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="needs approval")


def test_child_ask_reaches_queue_labelled():
    import ziro.subagents.orchestrator as orch
    from langgraph.store.memory import InMemoryStore
    from ziro.core.agent_models import ToolPolicy
    from ziro.tools.registry import ToolRegistry

    ran: list[str] = []

    class ChildGraph:
        async def ainvoke(self, _state, config, **_kwargs):
            answer = await asyncio.wrap_future(config["configurable"]["ask_human"].push(_request()))
            if answer.action == "allow":
                ran.append("tool")
            return {"messages": [HumanMessage("task"), AIMessage("finished")]}

    profile = SimpleNamespace(
        agent_id="tester", name="tester", description="", model=None, enabled=True, skills=[],
        load_tool_policy=lambda: ToolPolicy(), load_compaction_config=lambda: None,
        load_retry_config=lambda: None,
    )
    old_profile, old_graph = orch.get_subagent_profile, orch.get_child_graph
    orch.get_subagent_profile = lambda _agent_id: profile
    orch.get_child_graph = lambda *_args, **_kwargs: ChildGraph()

    async def run() -> tuple[object, ApprovalQueue]:
        queue = ApprovalQueue()
        ask = make_ask_human(queue, scope="turn:root", depth=0, lineage=())
        config: RunnableConfig = {"configurable": {"thread_id": "root", "user_id": "u", "agent_id": "default",
                                                   "ask_human": ask}}
        context = SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None, registry=ToolRegistry())

        def render(req: InterruptRequest) -> InterruptResponse:
            seen.append(req)
            return InterruptResponse(action="allow", source="human")

        consumer = asyncio.create_task(consume(queue, render))
        try:
            while queue.consumers == 0:
                await asyncio.sleep(0)
            result = await orch.run_subagent("tester", "task", state={"subagent_runs": []},
                                             config=config, spawn_ctx=context, policy=SpawnPolicy())
        finally:
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)
        return result, queue

    seen: list[InterruptRequest] = []
    try:
        result, _queue = asyncio.run(run())
    finally:
        orch.get_subagent_profile, orch.get_child_graph = old_profile, old_graph
    assert seen[0].reason.startswith("[tester, depth 1]")
    assert ran == ["tool"]
    assert result.status == "completed"


def test_grandchild_request_keeps_label():
    queue = ApprovalQueue()
    detach = queue.attach_consumer()
    ask = make_ask_human(queue, scope="turn:t", depth=0, lineage=())
    child = ask.child("tester", "r1", 1)
    grandchild = child.child("solver", "r2", 2)
    grandchild.push(_request())
    pending = queue.next()
    assert pending is not None
    assert pending.req.reason.startswith("[solver, depth 2]")
    assert pending.req.payload["child"] == {"agent_id": "solver", "run_id": "r2", "depth": 2}
    assert pending.lineage == ("r1", "r2")
    detach()


def test_request_limit_denies_after_max():
    queue = ApprovalQueue()
    ask = make_ask_human(queue, scope="turn:t", depth=0, lineage=())
    child = ask.child("tester", "r1", 1, max_requests=1)
    first = child.push(_request()).result()
    second = child.push(_request()).result()
    assert first.action == "deny"
    assert second.action == "deny"
    assert second.source == "policy"


def test_wait_clock_pauses_ancestors():
    async def run() -> None:
        parent = WaitClock()
        child = WaitClock(parent)
        child.open()
        assert child.open_waits == 1 and parent.open_waits == 1
        child.close()
        assert child.open_waits == 0 and parent.open_waits == 0
        await asyncio.sleep(0)

    asyncio.run(run())
