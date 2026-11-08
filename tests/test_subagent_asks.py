from __future__ import annotations

import asyncio

from ziro.graph.approvals import ApprovalQueue, make_ask_human
from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse
from ziro.subagents.orchestrator import WaitClock


def _request() -> InterruptRequest:
    return InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="needs approval")


def test_child_ask_reaches_queue_labelled():
    queue = ApprovalQueue()
    detach = queue.attach_consumer()
    ask = make_ask_human(queue, scope="turn:t", depth=0, lineage=())
    child = ask.child("tester", "r1", 1)
    future = child.push(_request())
    pending = queue.next()
    assert pending is not None
    assert pending.req.reason.startswith("[tester, depth 1]")
    assert pending.scope == "run:r1"
    queue.answer(pending.seq, InterruptResponse(action="allow", source="human"))
    assert future.result().action == "allow"
    detach()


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
