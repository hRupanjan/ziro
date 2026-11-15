"""The approval queue: one consumer answers prompts in place, the root's own first."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from ziro.graph.approvals import (
    ASK_HUMAN_KEY,
    AUTO_NOTE_KEY,
    CHILD_KINDS,
    LIVE_KEYS,
    ApprovalQueue,
    Pending,
    consume,
    make_ask_human,
)
from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse, render_non_interactive


def _req(reason: str = "Approve tool call: run_shell",
         kind: InterruptKind = InterruptKind.TOOL_PERMISSION) -> InterruptRequest:
    return InterruptRequest(kind=kind, reason=reason, options=["allow", "deny"])


def _answer(action: str = "allow") -> InterruptResponse:
    return InterruptResponse(action=action, source="human")


def _attached(default=None) -> ApprovalQueue:
    queue = ApprovalQueue(default) if default is not None else ApprovalQueue()
    queue.attach_consumer()
    return queue


def test_root_request_first_then_arrival_order():
    queue = _attached()
    queue.push(_req("child one"), scope="run:r1", depth=1, lineage=("r1",))
    queue.push(_req("child two"), scope="run:r2", depth=1, lineage=("r2",))
    queue.push(_req("root"), scope="turn:t1")

    seen: list[str] = []
    for _ in range(3):
        pending = queue.next()
        assert pending is not None
        seen.append(pending.req.reason)
        assert queue.answer(pending.seq, _answer()) is True
    assert seen == ["root", "child one", "child two"]


def test_current_never_replaced_by_new_push():
    queue = _attached()
    queue.push(_req("first"), scope="session")
    shown = queue.next()
    assert shown is not None
    queue.push(_req("second"), scope="session")
    assert queue.current() is shown
    assert queue.next() is shown


def test_answer_wakes_waiter_on_its_loop():
    queue = _attached()
    future = queue.push(_req(), scope="turn:t1")
    pending = queue.next()
    assert pending is not None

    got: list[InterruptResponse] = []

    def waiter() -> None:
        loop = asyncio.new_event_loop()
        try:
            got.append(loop.run_until_complete(asyncio.wrap_future(future, loop=loop)))
        finally:
            loop.close()

    thread = threading.Thread(target=waiter, daemon=True)
    thread.start()
    time.sleep(0.05)
    assert queue.answer(pending.seq, _answer()) is True
    thread.join(5)
    assert not thread.is_alive()
    assert got and got[0].action == "allow"


def test_cancelling_wrapped_await_cancels_future():
    queue = _attached()
    future = queue.push(_req(), scope="turn:t1")
    assert queue.next() is not None

    async def wait_then_cancel() -> None:
        task = asyncio.ensure_future(asyncio.wrap_future(future))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(wait_then_cancel())
    assert future.cancelled()
    assert len(queue) == 0
    assert queue.current() is None


def test_sync_tool_blocks_on_queue_from_executor():
    queue = _attached()
    future = queue.push(_req(), scope="turn:t1")
    pending = queue.next()
    assert pending is not None

    async def main() -> InterruptResponse:
        loop = asyncio.get_running_loop()
        waiter = loop.run_in_executor(None, future.result)
        await asyncio.sleep(0.05)
        assert not waiter.done()  # the executor thread is blocked on the queue
        assert queue.answer(pending.seq, _answer()) is True
        return await waiter

    assert asyncio.run(main()).action == "allow"


def test_subscriber_called_outside_lock():
    queue = _attached()
    held: list[bool] = []
    unsubscribe = queue.subscribe(lambda: held.append(queue._lock.locked()))  # noqa: SLF001 - the lock must be free
    queue.push(_req(), scope="session")
    unsubscribe()
    assert held == [False]


def test_cancel_runs_exact():
    queue = _attached()
    outer = queue.push(_req(), scope="run:r1", depth=1, lineage=("r1",))
    inner = queue.push(_req(), scope="run:r1/r2", depth=2, lineage=("r1", "r1/r2"))
    assert queue.cancel_runs({"r1"}) == 1
    assert outer.cancelled()
    assert not inner.done()
    assert len(queue) == 1


def test_cancel_scope_cancels_that_turn_only():
    queue = _attached()
    turn = queue.push(_req("turn one"), scope="turn:t1")
    other_turn = queue.push(_req("turn two"), scope="turn:t2")
    session = queue.push(_req("session"), scope="session")
    run = queue.push(_req("run"), scope="run:r1", depth=1, lineage=("r1",))
    assert queue.cancel_scope("turn:t1") == 1
    assert turn.cancelled()
    assert not other_turn.done() and not session.done() and not run.done()
    assert len(queue) == 3


def test_cancel_wakes_executor_waiter():
    queue = _attached()
    future = queue.push(_req(), scope="turn:t1")
    assert queue.next() is not None

    async def main() -> BaseException:
        loop = asyncio.get_running_loop()
        waiter = loop.run_in_executor(None, future.result)
        await asyncio.sleep(0.05)
        assert not waiter.done()
        assert queue.cancel_scope("turn:t1") == 1
        with pytest.raises(BaseException) as caught:  # noqa: PT011 - concrete type asserted below
            await waiter
        return caught.value

    assert isinstance(asyncio.run(main()), asyncio.CancelledError)  # spec 4.1: a cancelled wait reads as one


def test_close_cancels_everything_and_later_pushes_are_cancelled():
    queue = _attached()
    first = queue.push(_req(), scope="session")
    second = queue.push(_req(), scope="turn:t1")
    queue.close()
    assert first.cancelled() and second.cancelled()
    assert len(queue) == 0 and queue.current() is None
    late = queue.push(_req(), scope="session")
    assert late.cancelled()


def test_no_consumer_answers_with_default_at_once():
    queue = ApprovalQueue(lambda req: InterruptResponse(action="deny", source="auto_deny"))
    future = queue.push(_req(), scope="turn:t1")
    assert future.done() and not future.cancelled()
    response = future.result()
    assert response.action == "deny" and response.source == "auto_deny"
    assert response.payload[AUTO_NOTE_KEY] is True
    assert len(queue) == 0


def test_last_consumer_detaching_answers_queued_items_with_default():
    queue = ApprovalQueue(lambda req: InterruptResponse(action="deny", source="auto_deny"))
    detach = queue.attach_consumer()
    first = queue.push(_req("one"), scope="session")
    second = queue.push(_req("two"), scope="turn:t1")
    assert queue.consumers == 1 and len(queue) == 2
    detach()
    detach()  # idempotent: the count never goes negative
    assert queue.consumers == 0
    for future in (first, second):
        response = future.result(timeout=1)
        assert response.action == "deny" and response.payload[AUTO_NOTE_KEY] is True
    assert len(queue) == 0 and queue.current() is None


def test_render_failure_answers_deny_with_note():
    queue = _attached()
    future = queue.push(_req(), scope="turn:t1")
    pending = queue.next()
    assert pending is not None
    assert queue.fail(pending.seq, RuntimeError("the modal broke")) is True
    response = future.result()
    assert response.action == "deny" and response.source == "policy"
    assert response.payload[AUTO_NOTE_KEY] is True
    assert len(queue) == 0
    assert queue.turn_log("t1") == [(pending.req, response)]


def test_cancel_current_clears_it_and_notifies():
    queue = _attached()
    queue.push(_req(), scope="turn:t1")
    assert queue.next() is not None
    changes: list[Pending | None] = []
    unsubscribe = queue.subscribe(lambda: changes.append(queue.current()))
    assert queue.cancel_scope("turn:t1") == 1
    unsubscribe()
    assert queue.current() is None
    assert changes == [None]


def test_answer_racing_cancel_from_another_thread_is_harmless():
    for _ in range(25):
        queue = _attached()
        future = queue.push(_req(), scope="turn:t1")
        pending = queue.next()
        assert pending is not None
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []

        def answer() -> None:
            try:
                barrier.wait(5)
                queue.answer(pending.seq, _answer())
            except BaseException as exc:  # noqa: BLE001 - reported below
                errors.append(exc)

        def cancel() -> None:
            try:
                barrier.wait(5)
                queue.cancel_scope("turn:t1")
            except BaseException as exc:  # noqa: BLE001 - reported below
                errors.append(exc)

        threads = [threading.Thread(target=answer), threading.Thread(target=cancel)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        assert not errors
        assert future.done()
        assert len(queue) == 0


def test_answer_after_cancel_returns_false():
    queue = _attached()
    queue.push(_req(), scope="turn:t1")
    pending = queue.next()
    assert pending is not None
    assert queue.cancel_scope("turn:t1") == 1
    assert queue.answer(pending.seq, _answer()) is False


def test_turn_log_records_turn_answers():
    queue = _attached()
    queue.push(_req("turn"), scope="turn:t1")
    queue.push(_req("session"), scope="session")
    answered = _answer("allow")
    pending = queue.next()
    assert pending is not None and pending.req.reason == "turn"
    assert queue.answer(pending.seq, answered) is True
    other = queue.next()
    assert other is not None and other.req.reason == "session"
    assert queue.answer(other.seq, _answer("deny")) is True

    assert queue.turn_log("t1") == [(pending.req, answered)]
    assert queue.turn_log("t2") == []
    queue.drop_turn_log("t1")
    assert queue.turn_log("t1") == []


def test_scope_depth_mismatch_rejected():
    queue = _attached()
    with pytest.raises(ValueError):
        queue.push(_req(), scope="run:r1", depth=0)
    with pytest.raises(ValueError):
        queue.push(_req(), scope="turn:t1", depth=1)
    with pytest.raises(ValueError):
        queue.push(_req(), scope="session", depth=1)
    with pytest.raises(ValueError):
        queue.push(_req(), scope="elsewhere")
    with pytest.raises(ValueError):
        queue.push(_req(), scope="run:")


def test_child_request_of_another_kind_is_rejected():
    queue = _attached()
    assert CHILD_KINDS == frozenset({InterruptKind.TOOL_PERMISSION})
    with pytest.raises(ValueError):
        queue.push(_req(kind=InterruptKind.HANDOFF), scope="run:r1", depth=1, lineage=("r1",))
    queue.push(_req(), scope="run:r1", depth=1, lineage=("r1",))


def test_live_config_keys_and_ask_human_factory():
    assert ASK_HUMAN_KEY == "ask_human"
    assert LIVE_KEYS == frozenset({"lsp_manager", "skill_library", "event_channel", "ask_human",
                                   "child_tool_ran", "_wait_clock", "lease_owns", "plugin_gate", "registry"})
    assert ApprovalQueue().default is render_non_interactive

    queue = _attached()
    ask = make_ask_human(queue, scope="run:r1", depth=1, lineage=("r1",))
    future = ask.push(_req())
    pending = queue.next()
    assert pending is not None
    assert pending.depth == 1 and pending.lineage == ("r1",)
    assert queue.answer(pending.seq, _answer()) is True
    assert future.result(timeout=1).action == "allow"


def test_consume_answers_items_in_queue_order():
    queue = ApprovalQueue()
    seen: list[str] = []

    def render(req: InterruptRequest) -> InterruptResponse:
        seen.append(req.reason)
        return _answer()

    async def main() -> None:
        task = asyncio.ensure_future(consume(queue, render))
        await asyncio.sleep(0)  # lets the consumer attach
        first = queue.push(_req("first"), scope="turn:t1")
        second = queue.push(_req("second"), scope="turn:t1")
        assert (await asyncio.wait_for(asyncio.wrap_future(first), 2)).action == "allow"
        assert (await asyncio.wait_for(asyncio.wrap_future(second), 2)).action == "allow"
        queue.close()
        await asyncio.wait_for(task, 2)

    asyncio.run(main())
    assert seen == ["first", "second"]
    assert queue.consumers == 0


def test_consume_survives_a_raising_render():
    queue = ApprovalQueue()

    def render(req: InterruptRequest) -> InterruptResponse:
        raise RuntimeError("the modal broke")

    async def main() -> InterruptResponse:
        task = asyncio.ensure_future(consume(queue, render))
        await asyncio.sleep(0)
        future = queue.push(_req(), scope="turn:t1")
        response = await asyncio.wait_for(asyncio.wrap_future(future), 2)
        queue.close()
        await asyncio.wait_for(task, 2)
        return response

    response = asyncio.run(main())
    assert response.action == "deny" and response.source == "policy"
    assert response.payload[AUTO_NOTE_KEY] is True


def test_consume_awaits_a_renderer_object_with_an_async_call():
    queue = ApprovalQueue()

    class Render:
        async def __call__(self, req: InterruptRequest) -> InterruptResponse:
            return InterruptResponse(action="deny", source="human")

    async def main() -> None:
        task = asyncio.ensure_future(consume(queue, Render()))
        await asyncio.sleep(0)
        resp = await asyncio.wait_for(asyncio.wrap_future(queue.push(_req(), scope="turn:t1")), 2)
        assert resp.action == "deny" and resp.source == "human"
        queue.close()
        await asyncio.wait_for(task, 2)

    asyncio.run(main())
