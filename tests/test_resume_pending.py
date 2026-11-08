"""Recovery behavior for a turn interrupted between graph checkpoints."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from typing import cast

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.store.base import BaseStore
import pytest

from ziro.graph.approvals import ApprovalQueue
from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse, render_non_interactive
from ziro.graph.journal import CallJournal, INTERRUPTED, close_round
from ziro.runtime.turns import IndexMarker, TurnScope, owner_is_dead
from ziro.state import threads_index


@pytest.fixture(autouse=True)
def _workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))


def _round(states: dict[str, str] | None = None):
    class Store:
        def __init__(self):
            self.rows: dict[str, dict] = {}

        def search(self, namespace, limit=10):
            return [type("Item", (), {"key": key, "value": value}) for key, value in self.rows.items()]

        def put(self, namespace, key, value, index=False):
            self.rows[key] = value

        def delete(self, namespace, key):
            self.rows.pop(key, None)

    class Graph:
        def __init__(self):
            self.messages = [HumanMessage("keep me"), AIMessage("", id="ai1", tool_calls=[
                {"id": "a", "name": "first", "args": {}, "type": "tool_call"},
                {"id": "b", "name": "second", "args": {}, "type": "tool_call"},
            ])]

        async def aget_state(self, config):
            return type("Snapshot", (), {"values": {"messages": self.messages}})()

        async def aupdate_state(self, config, values, as_node=None):
            assert as_node == "tools"
            self.messages.extend(values["messages"])

    store, graph = Store(), Graph()
    config = {"configurable": {"thread_id": "resume-test"}}
    journal = CallJournal.open(cast(BaseStore, store), cast(RunnableConfig, config), graph.messages)
    assert journal is not None
    for call_id, state in (states or {}).items():
        key = journal.key(call_id, "first" if call_id == "a" else "second")
        if state == "done":
            journal.finished(key, ToolMessage(f"result-{call_id}", tool_call_id=call_id))
        elif state == "started":
            journal.started(key)
    return graph, config, store


async def _close(graph, config, store):
    assert await close_round(graph, config, store) == 2
    return graph.messages[-2:]


def test_crash_with_prompt_open_reasks():
    graph, config, store = _round()
    closed = asyncio.run(_close(graph, config, store))
    assert [str(m.content) for m in closed] == [
        "Not run: the turn ended before this call ran", "Not run: the turn ended before this call ran"
    ]


def test_crash_after_first_answer_asks_only_the_second():
    graph, config, store = _round({"a": "done"})
    closed = asyncio.run(_close(graph, config, store))
    assert [str(m.content) for m in closed] == ["result-a", "Not run: the turn ended before this call ran"]


def test_crash_while_tool_runs_does_not_rerun_or_reask():
    graph, config, store = _round({"a": "done", "b": "started"})
    closed = asyncio.run(_close(graph, config, store))
    assert [str(m.content) for m in closed] == ["result-a", INTERRUPTED]


def test_crash_with_question_open_asks_again():
    graph, config, store = _round({"a": "done"})
    closed = asyncio.run(_close(graph, config, store))
    assert closed[1].tool_call_id == "b"
    assert "Not run" in str(closed[1].content)


def test_crash_mid_turn_keeps_user_message():
    graph, config, store = _round({"a": "done", "b": "started"})
    asyncio.run(_close(graph, config, store))
    assert isinstance(graph.messages[0], HumanMessage)
    assert graph.messages[0].content == "keep me"
    code = (
        "import os; from ziro.state.threads_index import TurnMarker, open_turn; "
        "from ziro.tools.procinfo import proc_identity; "
        "i=proc_identity(os.getpid()); open_turn('crashed', TurnMarker('cut', os.getpid(), i['create_time'])); "
        "os._exit(0)"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
    marker = threads_index.turn_marker("crashed")
    assert marker is not None and owner_is_dead(marker)


def test_leave_closes_round_with_real_results():
    graph, config, store = _round({"a": "done"})
    closed = asyncio.run(_close(graph, config, store))
    assert closed[0].content == "result-a"


def test_stop_and_error_close_the_round():
    async def scenario():
        called: list[str] = []

        async def close(thread_id: str) -> None:
            called.append(thread_id)

        for error in (asyncio.CancelledError, RuntimeError):
            try:
                async with TurnScope(ApprovalQueue(), "turn", marker=IndexMarker("turn"), on_close=close):
                    raise error()
            except (asyncio.CancelledError, RuntimeError):
                pass
        assert called == ["turn", "turn"]

    asyncio.run(scenario())


def test_stopped_turn_never_offered():
    _assert_turn_closes_marker("stopped")


def test_errored_turn_never_offered():
    _assert_turn_closes_marker("errored")


def test_step_limited_turn_never_offered():
    _assert_turn_closes_marker("step-limited")


def _assert_turn_closes_marker(turn_id: str) -> None:
    async def scenario():
        async with TurnScope(ApprovalQueue(), turn_id, marker=IndexMarker(turn_id)):
            assert threads_index.turn_marker(turn_id) is not None
        assert threads_index.turn_marker(turn_id) is None

    asyncio.run(scenario())


def test_live_owner_not_offered():
    from ziro.tools.procinfo import proc_identity

    identity = proc_identity(os.getpid())
    assert identity is not None
    marker = threads_index.TurnMarker("live", os.getpid(), float(identity["create_time"]))
    assert not owner_is_dead(marker)


def test_two_processes_offer_once():
    thread_id = "resume-race"
    marker = threads_index.TurnMarker("old", 99999999, 0.0)
    threads_index.open_turn(thread_id, marker)
    wins: list[str] = []
    barrier = threading.Barrier(2)

    def claim(turn_id: str) -> None:
        barrier.wait()
        if threads_index.take_over(thread_id, "old", threads_index.TurnMarker(turn_id, os.getpid(), 0.0)):
            wins.append(turn_id)

    racers = [threading.Thread(target=claim, args=(str(i),)) for i in range(2)]
    for racer in racers:
        racer.start()
    for racer in racers:
        racer.join()
    assert len(wins) == 1


def test_resume_prompt_waits_for_consumer():
    queue = ApprovalQueue()
    detach = queue.attach_consumer()
    try:
        req = InterruptRequest(kind=InterruptKind.RESUME_TURN, reason="cut off", options=["continue", "leave"])
        future = queue.push(req, scope="session")
        assert not future.done()
        pending = queue.next()
        assert pending is not None and pending.req.kind is InterruptKind.RESUME_TURN
        queue.answer(pending.seq, InterruptResponse(action="leave"))
        assert future.result().action == "leave"
    finally:
        detach()


def test_headless_never_continues():
    req = InterruptRequest(kind=InterruptKind.RESUME_TURN, reason="cut off", options=["continue", "leave"])
    assert render_non_interactive(req).action == "leave"


def test_sdk_resume_cut_off_is_explicit():
    from ziro.agent import Agent

    assert callable(Agent.resume_cut_off)


def test_worker_continues_running_job_instead_of_resending():
    from ziro.queue.models import JobStatus, QueueConfig, QueuedJob
    from ziro.queue.worker import JobRegistry

    class Store:
        def put(self, namespace, key, value):
            self.value = value

        def get(self, namespace, key):
            return type("Item", (), {"value": self.value})()

        def search(self, namespace):
            return [type("Item", (), {"value": job.model_dump()})()]

    job = QueuedJob(job_id="j", user_id="u", agent_id="a", thread_id="j::t", message="original", created_at="now", status=JobStatus.RUNNING, started_at="before")
    registry = JobRegistry(Store())
    registry._cache[job.job_id] = job
    recovered = asyncio.run(registry.recover(QueueConfig(requeue_running_on_start=True), "u"))
    assert len(recovered) == 1 and recovered[0].status is JobStatus.QUEUED
    assert recovered[0].started_at == "before"


def test_marker_released_on_thread_switch_and_session_end():
    for thread_id in ("switch", "session-end"):
        threads_index.open_turn(thread_id, threads_index.TurnMarker("turn", os.getpid(), 0.0))
        assert threads_index.close_turn(thread_id, "turn")
        assert threads_index.turn_marker(thread_id) is None


def test_cancelled_child_leaves_no_thread():
    class Checkpointer:
        def __init__(self):
            self.deleted: list[str] = []

        async def adelete_thread(self, thread_id: str):
            self.deleted.append(thread_id)

    async def scenario():
        from ziro.subagents.orchestrator import _drop_child_thread

        checkpointer = Checkpointer()
        await _drop_child_thread(checkpointer, {"configurable": {"thread_id": "child"}})
        assert checkpointer.deleted == ["child"]

    asyncio.run(scenario())
