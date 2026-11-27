"""F58: the REPL runs on one ``SessionQueue`` (Task 6).

The REPL's per-thread ``InflightBuffer`` is gone: the producer puts a typed line
in the session queue (a full queue refuses it and says so, it never blocks), and
the consumer runs one item per turn boundary. The REPL has no stream, so turn
end is the only steer confirmation point: the turn's handle is closed, the
tokens its state recorded are read, and the rest go back to waiting.

These tests pin the three parts the ported suite cannot:

* a full queue rejects the line with the cap in the text,
* a turn that took a steer settles it as delivered once its state says so,
* a turn that failed to deliver one (or whose state cannot be read) restores it.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from rich.console import Console

from ziro.queue.session import SessionQueue
from ziro_cli.main import _next_queue_item, _queue_line, _settle_repl_turn


class _Graph:
    """A graph whose turn state is canned, unreadable, or aborted."""

    def __init__(self, values: dict | None = None, *, raises: bool | BaseException = False) -> None:
        self._values = values if values is not None else {}
        self._raises = raises
        self.reads = 0

    async def aget_state(self, config: dict) -> SimpleNamespace:
        self.reads += 1
        if isinstance(self._raises, BaseException):
            raise self._raises
        if self._raises:
            raise RuntimeError("the thread's state is unreadable")
        return SimpleNamespace(values=self._values)


class _Session:
    """The slice of ``ChatSession`` the turn-end settle reads."""

    def __init__(self, graph: _Graph) -> None:
        self.graph = graph
        self.config: dict = {"configurable": {}}


def _console() -> Console:
    return Console(record=True, width=100)


def _fill(queue: SessionQueue, count: int) -> None:
    for index in range(count):
        assert queue.put("message", f"line {index}") is not None


# ---------------------------------------------------------------------------
# The consumer: wait for a queued item without blocking the REPL's loop
# ---------------------------------------------------------------------------


async def test_repl_waiter_wakes_on_a_put_and_on_stop():
    """The consumer parks on the change event, so a put is seen at once and a
    stop (EOF / Ctrl-C) unblocks it without running anything."""
    queue = SessionQueue()
    changed = asyncio.Event()
    unsubscribe = queue.on_change(changed.set)
    stop = asyncio.Event()
    try:
        async def put_later() -> None:
            await asyncio.sleep(0.01)
            queue.put("message", "typed mid-turn")

        asyncio.get_running_loop().create_task(put_later())
        item = await asyncio.wait_for(_next_queue_item(queue, changed, stop), timeout=2)
        assert item is not None and item.payload == "typed mid-turn"

        # Nothing queued: the waiter parks instead of spinning.
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(_next_queue_item(queue, changed, stop), timeout=0.05)
    finally:
        stop.set()
        assert await asyncio.wait_for(_next_queue_item(queue, changed, stop), timeout=2) is None
        unsubscribe()


# ---------------------------------------------------------------------------
# The producer: a full queue rejects the line, it never blocks
# ---------------------------------------------------------------------------


def test_repl_full_queue_rejects_line():
    """The 17th line during a turn is refused, with the cap named in the text."""
    queue = SessionQueue()
    console = _console()
    _fill(queue, queue.max_messages)

    assert _queue_line(queue, console, "one too many") is False
    assert queue.count("message") == 16
    assert [item.payload for item in queue.items()][-1] == "line 15"
    assert console.export_text(clear=False).strip() == "queue full (16), line not queued"

    # A line the queue has room for is taken silently.
    queue.pop_next(queue.begin_drain())
    assert _queue_line(queue, console, "fits now") is True
    assert queue.count("message") == 16
    assert console.export_text(clear=False).strip() == "queue full (16), line not queued"


# ---------------------------------------------------------------------------
# Turn end: the handle is closed and the delivered tokens are kept
# ---------------------------------------------------------------------------


async def test_repl_takes_and_settles_steers_without_stream():
    """A turn takes its steer; the state's token is proof, so the steer is gone."""
    queue = SessionQueue()
    queue.put("steer", "check the tests")
    handle = queue.begin_turn()
    taken = handle.take()
    assert [steer.text for steer in taken] == ["check the tests"]

    session = _Session(_Graph({"steers_delivered": [taken[0].token]}))
    await _settle_repl_turn(queue, handle, session)  # type: ignore[arg-type]

    assert session.graph.reads == 1
    assert queue.items() == []
    assert handle.take() == []  # closed: no step takes a steer after the turn


async def test_repl_failed_turn_restores_steer():
    """A turn that recorded no delivered token loses nothing: the steer waits again."""
    queue = SessionQueue()
    queue.put("steer", "fix the failing test")
    handle = queue.begin_turn()
    assert len(handle.take()) == 1

    session = _Session(_Graph({}))  # the step never committed: nothing in state
    await _settle_repl_turn(queue, handle, session)  # type: ignore[arg-type]

    assert [
        (item.kind, item.payload, item.in_flight) for item in queue.items()
    ] == [("steer", "fix the failing test", False)]
    # It is the first item the next drain pops, and it runs as a plain message.
    assert queue.pop_next(queue.begin_drain()).payload == "fix the failing test"  # type: ignore[union-attr]


async def test_repl_unreadable_state_restores_steer_and_logs():
    """A failed token read settles with nothing known delivered, and says so in the log."""
    from loguru import logger

    queue = SessionQueue()
    queue.put("steer", "keep me")
    handle = queue.begin_turn()
    assert len(handle.take()) == 1

    records: list[str] = []
    sink = logger.add(lambda message: records.append(str(message)), level="WARNING")
    try:
        await _settle_repl_turn(queue, handle, _Session(_Graph(raises=True)))  # type: ignore[arg-type]
    finally:
        logger.remove(sink)

    assert [(item.kind, item.in_flight) for item in queue.items()] == [("steer", False)]
    assert any("steer" in record.lower() for record in records), records


async def test_repl_settle_reraises_an_aborted_token_read_after_settling():
    """A cancellation during the token read still settles, and then propagates."""
    queue = SessionQueue()
    queue.put("steer", "keep me")
    handle = queue.begin_turn()
    assert len(handle.take()) == 1

    session = _Session(_Graph(raises=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        await _settle_repl_turn(queue, handle, session)  # type: ignore[arg-type]

    assert session.graph.reads == 1
    assert [(item.kind, item.in_flight) for item in queue.items()] == [("steer", False)]
    assert handle.take() == []  # closed: no step takes a steer after the turn
