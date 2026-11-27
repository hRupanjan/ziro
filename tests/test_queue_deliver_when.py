"""F58 Task 8: ``queue_policy.deliver_when`` holds typed lines for background subagents.

``deliver_when: turn_end`` (the default) is today's behaviour and stays
byte-identical. ``all_idle`` holds a line the user typed WHILE a turn ran until
the thread's background subagents finish; a line typed while no turn runs is
sent at once, in both front-ends (user decision 2026-11-17).

``running`` counts only children still ``running`` or ``queued``: the registry
keeps a finished run until something reads it, so a finished, unread child must
never hold the queue (spec revision 10). The TUI releases a held line from
``_handle_subagent_done``, which drains before the completion notice (so it
works with ``notify_on_completion`` off too); the REPL has no push, so its
consumer polls once a second (spec revision 7).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage
from rich.console import Console

import ziro_cli.main as repl
from tests.test_tui import _FakeProfile, _FakeRunner, _until
from ziro.queue.models import QueueConfig
from ziro.queue.session import SessionQueue
from ziro_cli.tui.app import ZiroTUI
from ziro_cli.tui.messages import SubagentDone
from ziro_cli.tui.queue_panel import QueuePanel
from ziro_cli.tui.widgets import ChatInput
from ziro.subagents.models import SpawnPolicy


class _Children:
    """A stand-in for ``subagents.orchestrator.list_background_subagents``.

    ``runs`` is mutable so a test can let a child finish between two reads,
    exactly like the real registry (which lists a finished run until it is read).
    """

    def __init__(self, *statuses: str) -> None:
        self.runs: list[dict] = [
            {"handle": f"h{index}", "run_id": f"r{index}", "status": status}
            for index, status in enumerate(statuses)
        ]

    def __call__(self, thread_id: str) -> list[dict]:
        return list(self.runs)


@pytest.fixture
def children(monkeypatch) -> _Children:
    """Patch the one registry both front-ends read through."""
    import ziro.subagents.orchestrator as orchestrator

    registry = _Children()
    monkeypatch.setattr(orchestrator, "list_background_subagents", registry)
    return registry


@dataclass
class _HoldProfile(_FakeProfile):
    """The agent's ``queue_policy.yaml``: ``deliver_when`` and the message cap."""

    deliver_when: str = "all_idle"

    def load_queue_config(self) -> QueueConfig:
        return QueueConfig(deliver_when=self.deliver_when)  # type: ignore[arg-type]


def _policy(*, notify: bool) -> SpawnPolicy:
    return SpawnPolicy(background="always", notify_on_completion=notify, auto_reinvoke=False)


# ---------------------------------------------------------------------------
# TUI: hold, release, finished-but-unread, and no spin
# ---------------------------------------------------------------------------


async def test_all_idle_holds_messages_runs_reinvokes(children):
    """A held typed line waits while the re-invoke runs (it is not a message)."""
    children.runs = _Children("running").runs
    app = ZiroTUI(_FakeRunner(reply="ok"))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._deliver_when = "all_idle"
        app._queue.put("message", "typed while the child ran")
        app._queue.put("reinvoke", HumanMessage("re-invoke"))

        app._drain_pending()
        await app.workers.wait_for_complete()
        await pilot.pause()
        await app.workers.wait_for_complete()

        assert [human.content for human in app.runner.runs] == ["re-invoke"]  # type: ignore[union-attr]
        assert [(item.kind, item.payload) for item in app._queue.items()] == [
            ("message", "typed while the child ran")
        ]
        # The status line names both numbers, exactly (brief: `queued: <n>, ...`).
        panel = app.query_one(QueuePanel)
        assert panel.last_text.splitlines()[0] == "queued: 1, waiting for 1 subagent(s)"


@pytest.mark.parametrize("notify", [True, False])
async def test_subagent_finish_drains_held_messages_tui(children, notify):
    """A finishing child releases the held line, completion notices on or off."""
    children.runs = _Children("running").runs
    runner = _FakeRunner(reply="ok")
    runner.profile.load_subagent_policy = lambda: _policy(notify=notify)  # type: ignore[attr-defined]
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._deliver_when = "all_idle"
        app._queue.put("message", "held line")
        app._drain_pending()
        await pilot.pause()
        await pilot.pause()
        assert runner.runs == [], "the line ran while the child was still working"
        assert app._queue.count("message") == 1

        # The child finished: the registry lists it, and the UI hears the event.
        children.runs = _Children("completed").runs
        app.post_message(SubagentDone(run_id="r0", agent_id="scout", status="completed"))

        assert await _until(pilot, lambda: [h.content for h in runner.runs] == ["held line"])
        assert app._queue.items() == []


async def test_finished_unread_child_does_not_hold(children):
    """A finished run stays listed until read; it must not hold the user's line."""
    children.runs = _Children("completed").runs
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._deliver_when = "all_idle"
        assert app._hold_messages() is False
        app._queue.put("message", "not held")
        app._drain_pending()
        assert await _until(pilot, lambda: [h.content for h in runner.runs] == ["not held"])


async def test_held_messages_do_not_spin_drain(children, monkeypatch):
    """The drain end reschedules only when an item can actually run."""
    children.runs = _Children("running").runs
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._deliver_when = "all_idle"
        app._queue.put("message", "held line")
        app._queue.put("reinvoke", HumanMessage("re-invoke"))

        rescheduled: list[str] = []
        real = app.call_after_refresh

        def _spy(callback, *args, **kwargs):  # type: ignore[no-untyped-def]
            if getattr(callback, "__name__", "") == "_drain_pending":
                rescheduled.append("rescheduled")
                return None
            return real(callback, *args, **kwargs)

        monkeypatch.setattr(app, "call_after_refresh", _spy)
        await app._drain_seq(app._queue.begin_drain())
        await pilot.pause()

        assert [h.content for h in runner.runs] == ["re-invoke"]
        assert app._queue.count("message") == 1
        assert rescheduled == [], "a held message must not schedule another drain"


# ---------------------------------------------------------------------------
# REPL: an idle line is not held; a held line is released by the poll
# ---------------------------------------------------------------------------


def test_repl_idle_line_not_held(children):
    """A child is running, no turn: the line typed now is sent at once."""
    children.runs = _Children("running").runs
    queue = SessionQueue()
    console = Console(record=True, width=100)
    session = SimpleNamespace(thread_id="t1", request_stop=lambda: False)
    hold = repl._repl_holds_messages(QueueConfig(deliver_when="all_idle"), session)  # type: ignore[arg-type]
    assert hold is True  # the child really is running

    repl._route_typed_line(session, queue, console, "typed while idle", turn_running=False)  # type: ignore[arg-type]
    idle_item = queue.items()[0]
    assert idle_item.hold_exempt is True
    assert queue.pop_next(queue.begin_drain(), hold_messages=hold) is idle_item

    # The counterpart: a line typed DURING a turn is held, exactly as before.
    repl._route_typed_line(session, queue, console, "typed mid-turn", turn_running=True)  # type: ignore[arg-type]
    mid_turn = queue.items()[0]
    assert mid_turn.hold_exempt is False
    assert queue.has_ready(hold_messages=hold) is False


def test_repl_idle_line_waits_behind_a_held_line(children):
    """M1 is held; M2 typed while idle must not overtake it (FIFO, spec req. 7)."""
    children.runs = _Children("running").runs
    queue = SessionQueue()
    console = Console(record=True, width=100)
    session = SimpleNamespace(thread_id="t1", request_stop=lambda: False)
    hold = repl._repl_holds_messages(QueueConfig(deliver_when="all_idle"), session)  # type: ignore[arg-type]
    assert hold is True

    repl._route_typed_line(session, queue, console, "M1", turn_running=True)  # type: ignore[arg-type]
    repl._route_typed_line(session, queue, console, "M2", turn_running=False)  # type: ignore[arg-type]
    assert queue.pop_next(queue.begin_drain(), hold_messages=hold) is None, "M2 ran before M1"
    assert [item.hold_exempt for item in queue.items()] == [False, False]

    # The child finished: both run, in the order they were typed.
    assert queue.pop_next(queue.begin_drain()).payload == "M1"  # type: ignore[union-attr]
    assert queue.pop_next(queue.begin_drain()).payload == "M2"  # type: ignore[union-attr]


def test_repl_idle_command_is_not_held_behind_a_held_line(children):
    """M1 is held; an idle slash command still runs at once (a held `/tasks`
    would make the REPL look hung), and an idle chat line says it is queued."""
    children.runs = _Children("running").runs
    queue = SessionQueue()
    console = Console(record=True, width=100)
    session = SimpleNamespace(thread_id="t1", request_stop=lambda: False)
    hold = repl._repl_holds_messages(QueueConfig(deliver_when="all_idle"), session)  # type: ignore[arg-type]

    repl._route_typed_line(session, queue, console, "M1", turn_running=True)  # type: ignore[arg-type]
    repl._route_typed_line(session, queue, console, "/tasks", turn_running=False)  # type: ignore[arg-type]
    item = queue.pop_next(queue.begin_drain(), hold_messages=hold)
    assert item is not None and item.payload == "/tasks"

    repl._route_typed_line(session, queue, console, "M2", turn_running=False, all_idle=True)  # type: ignore[arg-type]
    assert "queued (behind waiting lines): M2" in console.export_text()


def test_repl_turn_end_shows_no_hold_notice():
    """Under ``turn_end`` nothing is held: a line typed while an earlier one still
    waits is queued without the "behind waiting lines" notice."""
    queue = SessionQueue()
    console = Console(record=True, width=100)
    session = SimpleNamespace(thread_id="t1", request_stop=lambda: False)

    repl._route_typed_line(session, queue, console, "M1", turn_running=True)  # type: ignore[arg-type]
    repl._route_typed_line(session, queue, console, "M2", turn_running=False)  # type: ignore[arg-type]
    assert "behind waiting lines" not in console.export_text()
    assert [i.payload for i in queue.items()] == ["M1", "M2"]


async def test_tui_idle_line_waits_behind_a_held_line(children):
    """M1 is held; M2 typed while idle queues behind it instead of running at once."""
    children.runs = _Children("running").runs
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._deliver_when = "all_idle"
        app._queue.put("message", "M1")  # typed while a turn ran, now held
        assert app._busy is False and app._turn_scheduled is False

        app.query_one(ChatInput).value = "M2"
        await pilot.press("enter")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert runner.runs == [], "M2 ran before the held M1"
        assert [item.payload for item in app._queue.items()] == ["M1", "M2"]

        children.runs = _Children("completed").runs
        app.post_message(SubagentDone(run_id="r0", agent_id="scout", status="completed"))
        assert await _until(pilot, lambda: [h.content for h in runner.runs] == ["M1", "M2"])


async def test_tui_line_typed_before_subagent_done_keeps_order(children):
    """The child already finished but SubagentDone is not handled yet: M1 is
    still queued, so M2 typed now queues behind it and both run in order."""
    children.runs = _Children("completed").runs
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._deliver_when = "all_idle"
        app._queue.put("message", "M1")  # held while the child ran
        assert app._hold_messages() is False

        app.query_one(ChatInput).value = "M2"
        await pilot.press("enter")
        assert await _until(pilot, lambda: [h.content for h in runner.runs] == ["M1", "M2"])


async def test_tui_idle_command_is_not_held_behind_a_held_line(children):
    """M1 is held; an idle slash command is dispatched at once, never queued
    behind the held line."""
    children.runs = _Children("running").runs
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._deliver_when = "all_idle"
        app._queue.put("message", "M1")

        app.query_one(ChatInput).value = "/no-such-command"
        await pilot.press("enter")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert [item.payload for item in app._queue.items()] == ["M1"]
        assert runner.runs == []


async def test_subagent_finish_drains_held_messages_repl(children, monkeypatch):
    """No push in the REPL: the consumer's bounded poll delivers after the child ends."""
    children.runs = _Children("running").runs
    monkeypatch.setattr(repl, "REPL_HOLD_POLL_S", 0.05)
    queue = SessionQueue()
    changed = asyncio.Event()
    unsubscribe = queue.on_change(changed.set)
    stop = asyncio.Event()
    session = SimpleNamespace(thread_id="t1")
    config = QueueConfig(deliver_when="all_idle")

    def hold() -> bool:
        return repl._repl_holds_messages(config, session)  # type: ignore[arg-type]

    queue.put("message", "held line")  # typed while a turn ran: not hold_exempt
    try:
        waiter = asyncio.ensure_future(repl._next_queue_item(queue, changed, stop, hold=hold))
        await asyncio.sleep(0.2)
        assert not waiter.done(), "the line ran while the child was still working"

        children.runs = _Children("completed").runs
        item = await asyncio.wait_for(waiter, timeout=2)
        assert item is not None and item.payload == "held line"
    finally:
        stop.set()
        unsubscribe()


# ---------------------------------------------------------------------------
# The default is unchanged
# ---------------------------------------------------------------------------


def test_turn_end_default_unchanged(children):
    """The default config never holds, even with a child running."""
    children.runs = _Children("running").runs
    assert QueueConfig().deliver_when == "turn_end"
    session = SimpleNamespace(thread_id="t1")

    assert repl._repl_holds_messages(QueueConfig(), session) is False  # type: ignore[arg-type]
    assert repl._repl_holds_messages(QueueConfig(deliver_when="all_idle"), session) is True  # type: ignore[arg-type]

    app = ZiroTUI(_FakeRunner(reply="ok"))  # the profile has no queue config: the default stands
    assert app._deliver_when == "turn_end"
    assert app._hold_messages() is False
    assert ZiroTUI(_FakeRunner(profile=_HoldProfile()))._deliver_when == "all_idle"
