"""F58: the TUI runs on one ``SessionQueue`` (Task 5a) and every turn end settles it (Task 5b).

The queue replaces the three pending lists (``_pending_input``,
``_pending_reinvokes``, ``_pending_wakes``) and gains the message cap the TUI
never had. These tests pin the parts of that swap the ported TUI tests do not:

* a failed item stops the drain and leaves the rest queued (spec 4.2),
* a full queue keeps the typed line in the input box (spec revision 6),
* boot mode queues typed lines under the default cap, with no runner or profile,
* a popped ``steer`` runs as a plain message, never as a slash command,
* a steer reaches the running turn, and every turn end (normal, failed,
  stopped) settles the turn's handle so an undelivered steer is restored
  (spec 4.3, revision 11), and
* the queue cap is read when the runner is handed to the constructor, and a
  steer waits for a resuming turn like any dispatched line.
"""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

import pytest

import ziro_cli.tui.app as app_module
from tests.test_tui import (
    _FakeProfile,
    _FakeRunner,
    _gated_macro_app,
    _start_gated,
    _transcript_text,
    _until,
)
from ziro.runtime.runner import TurnResult
from ziro_cli.tui.app import ZiroTUI
from ziro_cli.tui.widgets import ChatInput


@contextmanager
def _graph_loop_thread():
    """A real background loop, the way ``ziro_cli/main.py`` gives the app one."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        yield loop
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)


def _type(app, text: str) -> None:
    app.query_one(ChatInput).value = text


async def _release(pilot, runner) -> None:
    """Let a blocked fake turn finish (nothing pending is left for the loop teardown)."""
    runner.release.set()
    assert await _until(pilot, lambda: runner.finished >= runner.calls, timeout=3)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@dataclass
class _SteerRunner(_FakeRunner):
    """A fake runner that behaves like Tasks 3/4's graph at the steer seam.

    It takes the waiting steers through whatever handle the app installed
    (``steer_source.take()``), then blocks, the way a model call in flight does.
    ``hold_calls`` says how many turns block; ``ignore_cancel_calls`` how many of
    those swallow a cancellation (a tool that outlives ``/stop``);
    ``take_while_stuck`` keeps taking while stuck (a node still stepping after
    the stop); ``deliver_at_take``/``deliver_on_cancel`` commit the taken tokens
    to ``last_delivered_tokens`` the way the graph's state channel does.
    """

    started: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)
    taken: list = field(default_factory=list)
    cancelled: list = field(default_factory=list)
    calls: int = 0
    finished: int = 0
    hold_calls: int = 1
    ignore_cancel_calls: int = 0
    take_while_stuck: bool = False
    deliver_at_take: bool = False
    deliver_on_cancel: bool = False
    read_raises: bool = False
    reads: int = 0
    last_delivered_tokens: set = field(default_factory=set)

    def _commit(self) -> None:
        self.last_delivered_tokens = {steer.token for steer in self.taken}

    def _take(self) -> None:
        source = getattr(self, "steer_source", None)
        if source is None:
            return
        taken = source.take()
        self.taken.extend(taken)
        if taken and self.deliver_at_take:
            self._commit()

    async def run_turn(self, human, *, renderer, on_event=None) -> TurnResult:
        self.calls += 1
        self.runs.append(human)
        self.started.set()
        try:
            self._take()
            if self.calls <= self.hold_calls:
                stuck = self.calls <= self.ignore_cancel_calls
                while not self.release.is_set():
                    try:
                        if self.take_while_stuck:
                            self._take()
                        await asyncio.sleep(0.01)
                    except asyncio.CancelledError:
                        self.cancelled.append(self.calls)
                        if not stuck:
                            if self.deliver_on_cancel:
                                self._commit()
                            raise
            if self.deliver_on_cancel and self.taken:
                self._commit()
            return TurnResult(thread_id=self.thread_id, agent_id="fake", reply="ok")
        finally:
            self.finished += 1

    async def read_delivered_tokens(self) -> set:
        self.reads += 1
        if self.read_raises:
            raise RuntimeError("the thread's state is unreadable")
        return set(self.last_delivered_tokens)


# ---------------------------------------------------------------------------
# Task 5a: the queue itself
# ---------------------------------------------------------------------------


async def test_failed_item_leaves_rest_queued():
    """A failed item stops the drain; everything behind it stays queued."""
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    ran: list[str] = []

    async def _dispatch(text: str, *, await_turn: bool = False) -> None:
        if text == "boom":
            raise RuntimeError("the line failed")
        ran.append(text)

    async with app.run_test() as pilot:
        await pilot.pause()
        app._dispatch_line = _dispatch  # type: ignore[method-assign]
        app._queue.put("message", "boom")
        app._queue.put("message", "behind")
        await app._drain_seq(app._queue.begin_drain())
        # The failing item is gone (it ran and failed), the rest is still queued.
        assert ran == []
        assert [item.payload for item in app._queue.items()] == ["behind"]
        assert app.is_running, "the app died with the failing item"


async def test_tui_full_queue_keeps_text_in_input():
    """A full queue refuses the line, says so, and keeps the text to resend."""
    app = ZiroTUI(_FakeRunner(reply="ok"))
    async with app.run_test() as pilot:
        await pilot.pause()
        app._queue.max_messages = 1
        app._busy = True  # a turn runs: a typed line queues instead of running
        inp = app.query_one(ChatInput)
        inp.value = "first"
        await pilot.press("enter")
        await pilot.pause()
        inp.value = "overflow"
        await pilot.press("enter")
        await pilot.pause()
        assert [item.payload for item in app._queue.items()] == ["first"]
        assert inp.value == "overflow"  # never dropped: the user can resend it
        assert "queue full (1), line not queued" in _transcript_text(app)


async def test_boot_mode_queue_without_runner():
    """Boot mode has no runner and no profile: typed lines queue under the cap."""
    app = ZiroTUI()
    async with app.run_test() as pilot:
        await pilot.pause()
        for line in ("hello", "world"):
            app.query_one(ChatInput).value = line
            await pilot.press("enter")
            await pilot.pause()
        assert app._build_ready is False
        assert app._queue.max_messages == 16
        assert [(item.kind, item.payload) for item in app._queue.items()] == [
            ("message", "hello"), ("message", "world"),
        ]


async def test_popped_steer_with_slash_reaches_turn():
    """A steer is the user's text, not a command: a leading '/' is not parsed."""
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._queue.put("steer", "/etc/hosts is wrong")
        app._drain_pending()
        await app.workers.wait_for_complete()
        await pilot.pause()
        await app.workers.wait_for_complete()  # the drained turn
        await pilot.pause()
        assert [human.content for human in runner.runs] == ["/etc/hosts is wrong"]
        assert "Unknown command" not in _transcript_text(app)
        assert app._queue.items() == []


# ---------------------------------------------------------------------------
# Task 5b: the steer reaches the running turn; turn end settles it
# ---------------------------------------------------------------------------


async def test_stop_mid_stream_restores_steer():
    """A steer taken by a step that never committed goes back to waiting at /stop."""
    with _graph_loop_thread() as loop:
        runner = _SteerRunner(reply="ok", take_while_stuck=True)
        app = ZiroTUI(runner, graph_loop=loop)
        async with app.run_test() as pilot:
            await pilot.pause()
            _type(app, "hang please")
            await pilot.press("enter")
            assert await _until(pilot, lambda: app._turn_active and runner.calls == 1)
            app._queue.put("steer", "fix it")
            assert await _until(pilot, lambda: bool(runner.taken)), "the step never took the steer"

            app.action_stop_turn()
            assert await _until(pilot, lambda: not app._turn_active)
            # restored, then run as the next message: the correction is not lost
            assert await _until(
                pilot, lambda: [h.content for h in runner.runs] == ["hang please", "fix it"]
            )
            assert "stopped" in _transcript_text(app).lower()
            assert app._queue.items() == []
            await _release(pilot, runner)


async def test_late_steer_runs_next_as_message():
    """A steer queued after the last model call started runs first at turn end.

    It runs ahead of the line the user typed, and it runs as a plain message: the
    steer note belongs to the turn it was delivered into, not to the next one."""
    with _graph_loop_thread() as loop:
        runner = _SteerRunner(reply="ok")
        app = ZiroTUI(runner, graph_loop=loop)
        async with app.run_test() as pilot:
            await pilot.pause()
            _type(app, "first")
            await pilot.press("enter")
            assert await _until(pilot, lambda: app._turn_active and runner.calls == 1)

            # The last model call has started: this steer cannot reach this turn.
            app._queue.put("steer", "be careful")
            _type(app, "typed later")
            await pilot.press("enter")
            await pilot.pause()
            assert [item.payload for item in app._queue.items()] == ["be careful", "typed later"]

            runner.release.set()
            assert await _until(
                pilot,
                lambda: [h.content for h in runner.runs] == ["first", "be careful", "typed later"],
            )
            assert runner.taken == []  # never taken as a steer: it ran as a message


async def test_settle_before_deferred_switch():
    """The settle runs before the deferred switch, so the switch sees no in-flight steer."""
    with _graph_loop_thread() as loop:
        runner = _SteerRunner(reply="ok", take_while_stuck=True)
        app = ZiroTUI(runner, graph_loop=loop)
        seen: dict = {}
        async with app.run_test() as pilot:
            await pilot.pause()
            _type(app, "first")
            await pilot.press("enter")
            assert await _until(pilot, lambda: app._turn_active and runner.calls == 1)
            app._queue.put("steer", "fix it")
            assert await _until(pilot, lambda: bool(runner.taken))

            async def switch_like() -> None:
                seen["items"] = [(item.payload, item.in_flight) for item in app._queue.items()]

            assert app._defer_or_run("[dim]switch queued[/dim]", "thread switch", switch_like) is True
            runner.release.set()
            assert await _until(pilot, lambda: "items" in seen)
            assert seen["items"] == [("fix it", False)]
            assert await _until(pilot, lambda: [h.content for h in runner.runs] == ["first", "fix it"])


async def test_node_after_stop_takes_nothing(monkeypatch):
    """A node still stepping after /stop takes no steer, and the steer stays waiting."""
    monkeypatch.setattr(app_module, "STOP_WAIT_S", 0.1)
    with _graph_loop_thread() as loop:
        runner = _SteerRunner(reply="ok", ignore_cancel_calls=1, take_while_stuck=True)
        app = ZiroTUI(runner, graph_loop=loop)
        async with app.run_test() as pilot:
            await pilot.pause()
            app._drain_pending = lambda: None  # type: ignore[method-assign]
            _type(app, "hang please")
            await pilot.press("enter")
            assert await _until(pilot, lambda: app._turn_active and runner.calls == 1)
            app._queue.put("steer", "fix it")
            assert await _until(pilot, lambda: len(runner.taken) == 1)

            app.action_stop_turn()
            assert await _until(pilot, lambda: not app._turn_active)
            handle = runner.steer_source
            assert handle is not None
            assert handle.take() == []  # the handle is closed: nothing is taken after the stop
            assert [
                (item.kind, item.payload, item.in_flight) for item in app._queue.items()
            ] == [("steer", "fix it", False)]
            await _release(pilot, runner)


async def test_stop_after_step_commits_does_not_resend():
    """A step that commits while the stopped turn unwinds settles its steer as delivered."""
    with _graph_loop_thread() as loop:
        runner = _SteerRunner(reply="ok", deliver_on_cancel=True, take_while_stuck=True)
        app = ZiroTUI(runner, graph_loop=loop)
        async with app.run_test() as pilot:
            await pilot.pause()
            _type(app, "hang please")
            await pilot.press("enter")
            assert await _until(pilot, lambda: app._turn_active and runner.calls == 1)
            app._queue.put("steer", "fix it")
            assert await _until(pilot, lambda: bool(runner.taken))

            app.action_stop_turn()
            assert await _until(pilot, lambda: not app._turn_active)
            for _ in range(20):
                await pilot.pause()
            # delivered before the stop: removed, never re-sent as a message
            assert [h.content for h in runner.runs] == ["hang please"]
            assert app._queue.items() == []
            assert runner.last_delivered_tokens
            await _release(pilot, runner)


async def test_stop_before_task_starts_settles(monkeypatch):
    """A /stop that lands before the graph task takes its first step still settles the turn."""
    monkeypatch.setattr(app_module, "STOP_WAIT_S", 0.2)
    with _graph_loop_thread() as loop:
        runner = _SteerRunner(reply="ok", hold_calls=0)
        app = ZiroTUI(runner, graph_loop=loop)
        gate, entered = threading.Event(), threading.Event()

        def _hold() -> None:
            entered.set()
            gate.wait(10)

        loop.call_soon_threadsafe(_hold)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert await _until(pilot, entered.is_set)
            app._queue.put("steer", "fix it")
            _type(app, "hang please")
            await pilot.press("enter")
            # The turn's done signal exists but the blocked graph loop has not run
            # its _start yet: this stop lands before the task can take a step.
            assert await _until(pilot, lambda: app._turn_done is not None)
            app.action_stop_turn()
            gate.set()
            assert await _until(pilot, lambda: not app._turn_active, timeout=3)
            # The task never started, so no model call ran: the steer ran as the
            # next message (it was never taken), and the app is idle.
            assert await _until(pilot, lambda: [h.content for h in runner.runs] == ["fix it"])
            assert "hang please" not in [h.content for h in runner.runs]
            assert await _until(pilot, lambda: not app._busy and not app._turn_active)
            assert app._stopping is False


async def test_stop_wait_bounded_when_tool_ignores_cancel(monkeypatch):
    """A tool that swallows the cancel cannot stall the turn end past the bound."""
    monkeypatch.setattr(app_module, "STOP_WAIT_S", 0.1)
    with _graph_loop_thread() as loop:
        runner = _SteerRunner(reply="ok", ignore_cancel_calls=1, deliver_at_take=True, take_while_stuck=True)
        app = ZiroTUI(runner, graph_loop=loop)
        async with app.run_test() as pilot:
            await pilot.pause()
            _type(app, "hang please")
            await pilot.press("enter")
            assert await _until(pilot, lambda: app._turn_active and runner.calls == 1)
            app._queue.put("steer", "fix it")
            assert await _until(pilot, lambda: bool(runner.taken))

            started_at = time.monotonic()
            app.action_stop_turn()
            assert await _until(pilot, lambda: not app._turn_active, timeout=3)
            assert time.monotonic() - started_at < 2.0, "the turn end waited past its bound"
            assert runner.reads == 1, "the timed-out path must read the delivered tokens once"
            for _ in range(10):
                await pilot.pause()
            # The steer was committed before the stuck step: settled as delivered.
            assert [h.content for h in runner.runs] == ["hang please"]
            assert app._queue.items() == []
            await _release(pilot, runner)


async def test_second_stop_during_wait_does_not_wedge(monkeypatch):
    """A second /stop while the turn end waits only reports that the turn is stopping."""
    monkeypatch.setattr(app_module, "STOP_WAIT_S", 0.5)
    with _graph_loop_thread() as loop:
        runner = _SteerRunner(reply="ok", ignore_cancel_calls=1, take_while_stuck=True)
        app = ZiroTUI(runner, graph_loop=loop)
        ran: dict = {}
        async with app.run_test() as pilot:
            await pilot.pause()
            _type(app, "hang please")
            await pilot.press("enter")
            assert await _until(pilot, lambda: app._turn_active and runner.calls == 1)

            async def queued_switch() -> None:
                ran["switch"] = True

            assert app._defer_or_run("[dim]switch queued[/dim]", "thread switch", queued_switch) is True
            app.action_stop_turn()
            assert app._stopping is True
            await pilot.pause()
            await pilot.pause()
            app.action_stop_turn()  # inside the wait: must not cancel the worker mid-finally
            assert "stopping" in _transcript_text(app).lower()
            assert await _until(pilot, lambda: not app._turn_active, timeout=3)
            # The deferred action still ran: the worker was not cancelled mid-finally.
            assert await _until(pilot, lambda: ran.get("switch") is True)
            assert await _until(pilot, lambda: not app._busy)
            assert app._stopping is False
            await _release(pilot, runner)


async def test_stop_during_settle_window_reports(monkeypatch):
    """A /stop landing while the turn's finally settles says so, never nothing."""
    with _graph_loop_thread() as loop:
        runner = _SteerRunner(reply="ok", hold_calls=0)
        app = ZiroTUI(runner, graph_loop=loop)
        settling = asyncio.Event()
        settle_gate = asyncio.Event()
        original = ZiroTUI._delivered_tokens

        async def slow_settle(self, resolved):
            settling.set()
            await settle_gate.wait()
            return await original(self, resolved)

        monkeypatch.setattr(ZiroTUI, "_delivered_tokens", slow_settle)
        async with app.run_test() as pilot:
            await pilot.pause()
            _type(app, "hello")
            await pilot.press("enter")
            assert await _until(pilot, settling.is_set, timeout=3)
            assert app._turn_active and app._settling and not app._stopping

            app.action_stop_turn()  # inside the settle: report, do not cancel it
            assert "stopping" in _transcript_text(app).lower()
            assert app._stopping is False

            settle_gate.set()
            assert await _until(pilot, lambda: not app._turn_active, timeout=3)
            assert app._settling is False


@dataclass
class _SlowDisplayRunner(_SteerRunner):
    """The graph part returns at once; the display hook then holds the turn open."""

    displaying: threading.Event = field(default_factory=threading.Event)

    async def display_reply(self, res) -> str:
        self.displaying.set()
        await asyncio.sleep(30)  # a slow MessageDisplay hook or voice read-back
        return res.reply


async def test_stop_during_display_hook_cancels_turn():
    """/stop after the graph task returned, while the worker still finishes the turn,
    cancels the turn and says so (it is not a silent no-op)."""
    with _graph_loop_thread() as loop:
        runner = _SlowDisplayRunner(reply="ok", hold_calls=0)
        app = ZiroTUI(runner, graph_loop=loop)
        async with app.run_test() as pilot:
            await pilot.pause()
            _type(app, "hello")
            await pilot.press("enter")
            assert await _until(pilot, runner.displaying.is_set)
            assert app._turn_active and app._turn_result is not None and app._turn_result.done()
            app.action_stop_turn()
            assert await _until(pilot, lambda: not app._turn_active, timeout=3)
            assert "stopped" in _transcript_text(app).lower()
            assert app._stopping is False and app._settling is False


async def test_stop_works_on_next_turn_after_timeout(monkeypatch):
    """After a timed-out stop the next turn's /stop cancels that turn."""
    monkeypatch.setattr(app_module, "STOP_WAIT_S", 0.1)
    with _graph_loop_thread() as loop:
        runner = _SteerRunner(reply="ok", hold_calls=2, ignore_cancel_calls=1)
        app = ZiroTUI(runner, graph_loop=loop)
        async with app.run_test() as pilot:
            await pilot.pause()
            _type(app, "first")
            await pilot.press("enter")
            assert await _until(pilot, lambda: app._turn_active and runner.calls == 1)
            app.action_stop_turn()
            assert await _until(pilot, lambda: not app._turn_active, timeout=3)

            _type(app, "second")
            await pilot.press("enter")
            assert await _until(pilot, lambda: app._turn_active and runner.calls == 2)
            app.action_stop_turn()
            assert await _until(pilot, lambda: not app._turn_active, timeout=3)
            assert runner.cancelled == [1, 2]
            assert [h.content for h in runner.runs] == ["first", "second"]
            await _release(pilot, runner)


async def test_macro_stop_unchanged(monkeypatch):
    """A macro run has no done signal: /stop keeps today's worker-group cancel."""
    cmd, gate, started = _gated_macro_app(monkeypatch)
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _start_gated(app, pilot, cmd, started)
        assert app._busy and app._turn_active
        assert app._turn_result is None  # a macro run has no done signal

        app.action_stop_turn()
        assert await _until(pilot, lambda: not app._turn_active)
        assert "stopped" in _transcript_text(app).lower()
        assert "stopping" not in _transcript_text(app).lower()
        assert app._stopping is False
        assert runner.runs == []
        gate.set()


async def test_turn_without_graph_loop_settles():
    """With no graph loop the turn runs inline: its end still settles the handle."""
    runner = _SteerRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        _type(app, "first")
        await pilot.press("enter")
        assert await _until(pilot, lambda: app._turn_active and runner.calls == 1)
        app._queue.put("steer", "fix it")
        runner.release.set()
        assert await _until(pilot, lambda: [h.content for h in runner.runs] == ["first", "fix it"])
        assert app._turn_active is False
        assert app._stopping is False
        assert app._queue.items() == []


async def test_settle_runs_when_token_read_fails(monkeypatch):
    """An unreadable state settles with no token: the steer goes back, never lost."""
    monkeypatch.setattr(app_module, "STOP_WAIT_S", 0.1)
    with _graph_loop_thread() as loop:
        runner = _SteerRunner(reply="ok", ignore_cancel_calls=1, read_raises=True, take_while_stuck=True)
        app = ZiroTUI(runner, graph_loop=loop)
        async with app.run_test() as pilot:
            await pilot.pause()
            _type(app, "hang please")
            await pilot.press("enter")
            assert await _until(pilot, lambda: app._turn_active and runner.calls == 1)
            app._queue.put("steer", "fix it")
            assert await _until(pilot, lambda: bool(runner.taken))

            app.action_stop_turn()
            assert await _until(pilot, lambda: not app._turn_active, timeout=3)
            assert runner.reads == 1
            assert await _until(
                pilot, lambda: [h.content for h in runner.runs] == ["hang please", "fix it"]
            )
            await _release(pilot, runner)


# ---------------------------------------------------------------------------
# Carried from the Task 5a review
# ---------------------------------------------------------------------------


async def test_popped_steer_waits_for_the_resumed_turn():
    """A popped steer takes the same ``_resume_ready`` gate as a dispatched line."""
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._resume_ready.clear()  # a cut-off turn is being resumed: it owns the thread
        app._queue.put("steer", "fix it")
        app._drain_pending()
        await pilot.pause()
        await pilot.pause()
        assert runner.runs == []

        app._resume_ready.set()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert [h.content for h in runner.runs] == ["fix it"]
        assert app._queue.items() == []


@dataclass
class _QueueProfile(_FakeProfile):
    inflight_max_depth: int = 7
    broken: bool = False

    def load_queue_config(self):
        if self.broken:
            raise RuntimeError("no queue config for this profile")
        from ziro.queue.models import QueueConfig

        return QueueConfig(inflight_max_depth=self.inflight_max_depth)


def test_constructor_reads_the_queue_cap():
    """A runner handed to the constructor (the production ``run_tui`` path) reads the cap."""
    app = ZiroTUI(_FakeRunner(profile=_QueueProfile()))
    assert app._queue.max_messages == 7


def test_queue_cap_fallback_is_logged():
    """A tolerant read that fails keeps the default and says so in the file log."""
    from loguru import logger

    records: list[str] = []
    sink = logger.add(lambda message: records.append(str(message)), level="WARNING")
    try:
        app = ZiroTUI(_FakeRunner(profile=_QueueProfile(broken=True)))
    finally:
        logger.remove(sink)
    assert app._queue.max_messages == 16
    assert any("queue cap" in record.lower() for record in records), records


@pytest.mark.parametrize("depth", [1, 32])
def test_queue_cap_accepts_the_agents_value(depth):
    """The cap is the agent's own number, not a clamped or re-derived one."""
    app = ZiroTUI(_FakeRunner(profile=_QueueProfile(inflight_max_depth=depth)))
    assert app._queue.max_messages == depth
