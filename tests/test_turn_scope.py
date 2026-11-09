"""F45 Task 0.2: the turn scope (``runtime/turns.py``) and the turn-open marker
(``state/threads_index.py``, ``tools/procinfo.py``).

Spec: docs/superpowers/specs/2026-11-04-child-approvals-mailbox-design.md, 4.1 and 4.5.
"""

from __future__ import annotations

import asyncio
import os
import threading

import psutil
import pytest

from ziro.graph.approvals import ApprovalQueue
from ziro.graph.interrupts import InterruptKind, InterruptRequest
from ziro.runtime import turns
from ziro.state import threads_index as ti
from ziro.tools import procinfo


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    return tmp_path


def _req() -> InterruptRequest:
    return InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION, reason="approve", payload={"tool": "x"}
    )


def _marker(turn_id: str) -> ti.TurnMarker:
    return ti.TurnMarker(turn_id=turn_id, pid=os.getpid(), create_time=1.0)


async def test_scope_clears_marker_on_finish_cancel_and_error(ws):
    queue = ApprovalQueue()
    thread_id = "thread-1"
    marker = turns.IndexMarker(thread_id)

    async with turns.TurnScope(queue, thread_id, marker=marker) as scope:
        live = ti.turn_marker(thread_id)
        assert live is not None
        assert live.turn_id == scope.turn_id
        assert live.pid == os.getpid()
        assert scope.scope == f"turn:{scope.turn_id}"
        assert scope.stopped_or_errored is False
    assert ti.turn_marker(thread_id) is None

    with pytest.raises(asyncio.CancelledError):
        async with turns.TurnScope(queue, thread_id, marker=marker) as scope:
            raise asyncio.CancelledError
    assert scope.stopped_or_errored is True
    assert ti.turn_marker(thread_id) is None

    with pytest.raises(RuntimeError):
        async with turns.TurnScope(queue, thread_id, marker=marker) as scope:
            raise RuntimeError("boom")
    assert scope.stopped_or_errored is True
    assert ti.turn_marker(thread_id) is None


async def test_scope_cancels_its_turn_items(ws):
    queue = ApprovalQueue()
    detach = queue.attach_consumer()
    thread_id = "thread-2"
    try:
        async with turns.TurnScope(queue, thread_id, marker=turns.IndexMarker(thread_id)) as scope:
            own = queue.push(_req(), scope=scope.scope)
            other = queue.push(_req(), scope="session")
            assert own.cancelled() is False
            assert other.cancelled() is False
            assert len(queue) == 2
        assert own.cancelled() is True
        assert other.cancelled() is False
        assert len(queue) == 1
        shown = queue.next()
        assert shown is not None and shown.scope == "session"
    finally:
        detach()


async def test_on_close_runs_only_on_cancel_or_error(ws):
    queue = ApprovalQueue()
    thread_id = "thread-3"
    calls: list[str] = []

    async def on_close(thread: str) -> None:
        calls.append(thread)

    async with turns.TurnScope(
        queue, thread_id, marker=turns.IndexMarker(thread_id), on_close=on_close
    ):
        pass
    assert calls == []

    with pytest.raises(RuntimeError):
        async with turns.TurnScope(
            queue, thread_id, marker=turns.IndexMarker(thread_id), on_close=on_close
        ):
            raise RuntimeError("boom")
    assert calls == [thread_id]

    with pytest.raises(asyncio.CancelledError):
        async with turns.TurnScope(
            queue, thread_id, marker=turns.IndexMarker(thread_id), on_close=on_close
        ):
            raise asyncio.CancelledError
    assert calls == [thread_id, thread_id]


def test_take_over_is_compare_and_swap(ws):
    thread_id = "thread-4"
    ti.open_turn(thread_id, _marker("turn-old"))
    wins: list[str] = []
    barrier = threading.Barrier(2)

    def race(n: int) -> None:
        new = _marker(f"turn-new-{n}")
        barrier.wait()
        if ti.take_over(thread_id, "turn-old", new):
            wins.append(new.turn_id)

    threads = [threading.Thread(target=race, args=(n,)) for n in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wins) == 1  # exactly one of the two racers won the compare-and-swap
    live = ti.turn_marker(thread_id)
    assert live is not None and live.turn_id == wins[0]
    # the stale old turn id no longer matches: a third takeover loses
    assert ti.take_over(thread_id, "turn-old", _marker("turn-late")) is False
    assert ti.turn_marker(thread_id).turn_id == wins[0]


def test_fork_drops_marker(ws):
    ti.record_turn("src", "u1", "default", "hello world", flavour=None)
    ti.open_turn("src", _marker("turn-src"))
    ti.fork_entry("src", "dst", title=None, message_id="m1")
    assert ti.turn_marker("dst") is None  # a fork never inherits a turn in flight
    assert ti.turn_marker("src") is not None
    ti.open_turn("dst", _marker("turn-dst"))
    marker = ti.turn_marker("dst")
    assert marker is not None and marker.turn_id == "turn-dst"


def test_access_denied_counts_as_alive_when_asked(monkeypatch):
    def _denied(pid: int) -> None:
        raise psutil.AccessDenied(pid)

    monkeypatch.setattr(procinfo.psutil, "Process", _denied)
    assert procinfo.is_alive(4321) is False
    assert procinfo.is_alive(4321, access_denied_alive=True) is True
    assert procinfo.is_alive(4321, {"create_time": 1.0}, access_denied_alive=True) is True
    # the marker owner check asks for the access-denied-is-alive reading (4.5)
    assert turns.owner_is_dead(_marker("turn-x")) is False


def test_an_unknown_start_time_reads_a_live_pid_as_alive(ws, monkeypatch):
    """proc_identity unavailable: the marker keeps no start time, round-trips, and its live owner is not dead."""
    from ziro.runtime.turns import owner_is_dead

    monkeypatch.setattr(turns, "proc_identity", lambda pid: None)
    marker = turns._this_process_marker("t")
    assert marker.create_time is None
    ti.open_turn("unknown-start", marker)
    assert ti.turn_marker("unknown-start") == marker
    assert not owner_is_dead(marker)


async def test_agent_aclose_lets_an_open_turn_clean_up_before_the_store_closes(ws):
    """A turn waiting on a prompt is cancelled and awaited by aclose, so its marker is cleared first."""
    from contextlib import asynccontextmanager

    from ziro.agent import Agent

    order: list[str] = []
    queue = ApprovalQueue()

    class _Marker:
        def open(self, marker): ...
        def close(self, turn_id): order.append("turn closed")

    class _Runner:
        def __init__(self): self.queue = queue
        def make_human(self, message, attach): return message, []
        @asynccontextmanager
        async def session(self):
            try:
                yield self
            finally:
                order.append("store closed")
        async def run_turn(self, human, *, renderer, on_event=None):
            async with turns.TurnScope(queue, "t", marker=_Marker()):
                started.set()
                await asyncio.Event().wait()

    started = asyncio.Event()
    agent = Agent(user="u")
    agent._runner = _Runner()  # type: ignore[assignment]
    turn = asyncio.ensure_future(agent.aturn("hi"))
    await started.wait()
    await asyncio.wait_for(agent.__aexit__(None, None, None), 5)
    assert order == ["turn closed", "store closed"]
    with pytest.raises(asyncio.CancelledError):
        await turn
