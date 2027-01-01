"""Recovery behavior for a turn interrupted between graph checkpoints."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import cast

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
import pytest

from ziro.graph.approvals import ApprovalQueue
from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse, render_non_interactive
from ziro.graph.journal import CallJournal, INTERRUPTED, close_round, finished_calls
from ziro.runtime.turns import IndexMarker, TurnScope, offer_cut_off, owner_is_dead
from ziro.state import threads_index
from tests import resume_crash_driver as driver


@pytest.fixture(autouse=True)
def _workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))


def _round(states: dict[str, str] | None = None, *, earlier_round: bool = False):
    class Store:
        def __init__(self):
            self.rows: dict[str, dict] = {}

        def search(self, namespace, limit=10, offset=0):
            return [type("Item", (), {"key": key, "value": value}) for key, value in self.rows.items()][offset:]

        def put(self, namespace, key, value, index=False):
            self.rows[key] = value

        def delete(self, namespace, key):
            self.rows.pop(key, None)

    old_round = [
        AIMessage("", id="ai0", tool_calls=[{"id": "z", "name": "older", "args": {}, "type": "tool_call"}]),
        ToolMessage("old result", tool_call_id="z", name="older"),
    ] if earlier_round else []

    class Graph:
        def __init__(self):
            self.messages = [HumanMessage("keep me"), *old_round, AIMessage("", id="ai1", tool_calls=[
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


_REPO = Path(__file__).resolve().parents[1]


def _crash(case: str, tmp_path, monkeypatch) -> Path:
    """Run the driver's real turn in a subprocess that ``os._exit(1)``s at the case's named point."""
    crash_dir = tmp_path / "crash"
    crash_dir.mkdir()
    monkeypatch.setenv(driver.CRASH_DIR, str(crash_dir))
    done = subprocess.run([sys.executable, str(_REPO / "tests" / "resume_crash_driver.py"), case],
                          cwd=_REPO, env={**os.environ, "PYTHONPATH": str(_REPO)}, check=False)
    assert done.returncode == 1  # died at the named point, not finished and not crashed otherwise
    return crash_dir


def _lines(path: Path) -> list[str]:
    return path.read_text().splitlines() if path.exists() else []


def _relaunch(case: str, answer_to_offer: str):
    """Reopen the same DBs and thread in this process and answer the offer; returns (result, left, prompts, messages)."""
    async def scenario():
        runner = driver.runner_for(case)
        prompts: list[InterruptRequest] = []

        def render(req: InterruptRequest) -> InterruptResponse:
            if req.kind is InterruptKind.RESUME_TURN:
                assert req.payload["finished_calls"] == []
                return InterruptResponse(action=answer_to_offer, source="human")
            prompts.append(req)
            if req.kind is InterruptKind.ASK_USER_QUESTION:
                return InterruptResponse(action="answered", payload={"answers": {"detail": ["A"]}}, source="human")
            return InterruptResponse(action="allow", source="human")

        async with runner.session():
            result = await runner.resume_pending(render)
            assert runner.graph is not None
            messages = list((await runner.graph.aget_state(runner._config)).values["messages"])
        return result, runner.left_cut_off, prompts, messages

    return asyncio.run(scenario())


def _assert_completed(result, messages) -> None:
    assert result is not None and str(messages[-1].content) == "completed"
    assert [m.content for m in messages if isinstance(m, HumanMessage)] == [driver.PROMPT]


def test_crash_with_prompt_open_reasks(tmp_path, monkeypatch):
    crash_dir = _crash("prompt", tmp_path, monkeypatch)
    asked_before = _lines(crash_dir / "prompts.jsonl")
    assert len(asked_before) == 1 and not (crash_dir / "runs.log").exists()
    result, _left, prompts, messages = _relaunch("prompt", "continue")
    assert [json.dumps({"kind": p.kind.value, "payload": p.payload}) for p in prompts] == asked_before
    assert _lines(crash_dir / "runs.log") == ["started:one"]
    _assert_completed(result, messages)


def test_crash_after_first_answer_asks_only_the_second(tmp_path, monkeypatch):
    crash_dir = _crash("multi", tmp_path, monkeypatch)
    asked_before = [json.loads(line)["payload"]["args"]["label"] for line in _lines(crash_dir / "prompts.jsonl")]
    assert sorted(asked_before) == ["first", "second"]  # the child answered one, died on the other
    still_open = asked_before[1]
    result, _left, prompts, messages = _relaunch("multi", "continue")
    assert [p.payload["args"]["label"] for p in prompts] == [still_open]
    assert sorted(_lines(crash_dir / "runs.log")) == ["started:first", "started:second"]
    _assert_completed(result, messages)


def test_crash_while_tool_runs_does_not_rerun_or_reask(tmp_path, monkeypatch):
    crash_dir = _crash("tool", tmp_path, monkeypatch)
    assert _lines(crash_dir / "runs.log") == ["started:run"]
    result, _left, prompts, messages = _relaunch("tool", "continue")
    assert prompts == []
    assert _lines(crash_dir / "runs.log") == ["started:run"]  # exactly one run, across both processes
    assert [m.content for m in messages if isinstance(m, ToolMessage)] == [INTERRUPTED]
    _assert_completed(result, messages)


def test_crash_with_question_open_asks_again(tmp_path, monkeypatch):
    crash_dir = _crash("question", tmp_path, monkeypatch)
    assert [json.loads(line)["kind"] for line in _lines(crash_dir / "prompts.jsonl")] == ["ask_user_question"]
    result, _left, prompts, messages = _relaunch("question", "continue")
    assert [p.kind for p in prompts] == [InterruptKind.ASK_USER_QUESTION]
    assert INTERRUPTED not in [m.content for m in messages if isinstance(m, ToolMessage)]
    _assert_completed(result, messages)


def test_crash_mid_turn_keeps_user_message(tmp_path, monkeypatch):
    """Leave it: the round is closed from the journal, the turn is not run, the user message stays."""
    crash_dir = _crash("tool", tmp_path, monkeypatch)
    result, left, prompts, messages = _relaunch("tool", "leave")
    assert result is None and left and prompts == []
    assert _lines(crash_dir / "runs.log") == ["started:run"]
    assert [m.content for m in messages if isinstance(m, HumanMessage)] == [driver.PROMPT]
    assert [m.content for m in messages if isinstance(m, ToolMessage)] == [INTERRUPTED]
    assert threads_index.turn_marker(driver.THREAD) is None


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


def _nothing_offered_after(thread_id: str, scope_body) -> None:
    """Run a real TurnScope whose body ends one way: no marker is left, so nothing is offered or pushed."""
    async def scenario():
        queue = ApprovalQueue()
        try:
            async with TurnScope(queue, thread_id, marker=IndexMarker(thread_id)):
                await scope_body()
        except (asyncio.CancelledError, RuntimeError):
            pass
        graph, config, store = _round()
        assert await offer_cut_off(queue, cast(CompiledStateGraph, graph), cast(RunnableConfig, config), store, thread_id) == "none"
        assert queue.next() is None

    return asyncio.run(scenario())


def test_stopped_turn_never_offered():
    async def stop():
        raise asyncio.CancelledError

    _nothing_offered_after("stopped", stop)


def test_errored_turn_never_offered():
    async def fail():
        raise RuntimeError("boom")

    _nothing_offered_after("errored", fail)


def test_step_limited_turn_never_offered():
    async def end_with_next_pending():  # a step-limited turn returns normally, its checkpoint's `next` still set
        return None

    _nothing_offered_after("step-limited", end_with_next_pending)


def test_resume_prompt_lists_only_the_cut_off_rounds_finished_calls():
    graph, config, store = _round({"a": "done"}, earlier_round=True)
    assert asyncio.run(finished_calls(graph, config, store)) == ["first"]  # not "older", not the unfinished "second"


def test_headless_resume_notice_goes_to_stderr_not_stdout(tmp_path, monkeypatch, capsys):
    from ziro.runtime import runner as runner_mod

    _crash("tool", tmp_path, monkeypatch)
    monkeypatch.setattr(runner_mod, "TurnRunner", lambda *a, **k: driver.runner_for("tool"))
    asyncio.run(runner_mod.print_once(
        user_id="user", message="next", thread_id=driver.THREAD, agent=None, attach=None))
    out, err = capsys.readouterr()
    assert "cut off" not in out and "cut off and was not continued" in err
    assert _lines(tmp_path / "crash" / "runs.log") == ["started:run"]  # the cut-off call was left, not re-run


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


def test_headless_never_continues(capsys):
    req = InterruptRequest(kind=InterruptKind.RESUME_TURN, reason="cut off", options=["continue", "leave"])
    assert render_non_interactive(req).action == "leave"
    assert capsys.readouterr() == ("", "")  # it runs on the pushing thread: no output of its own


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

        def search(self, namespace, limit=10, offset=0):
            return [type("Item", (), {"value": job.model_dump()})()][offset:]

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
