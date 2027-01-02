"""F58 Task 7: ``/steer``, ``/queue``, the queue panel and the switch clear.

``/steer`` and ``/queue`` are front-end commands: the TUI and the REPL each own a
``SessionQueue`` and know whether a turn is running, while a registry handler is
given the session only. So these tests drive both front-ends and the pure
helpers they share (``ziro_cli.commands.queue_cmds``):

* a mid-turn ``/steer`` is queued for the running turn; idle it becomes a plain
  message, so text starting with ``/`` reaches the model intact,
* an ``@handle`` steer is refused (F47 replaces that branch),
* ``/queue`` lists (id, kind, the first 60 characters), drops, edits and
  reorders, and an in-flight steer cannot be dropped,
* both front-ends run ``/queue`` mid-turn, while every OTHER command typed
  mid-turn is a ``message`` item in the REPL (it must never swap the graph
  under the running turn),
* one clear on a thread or agent switch drops the old thread's steers,
  re-invokes and wakes, and keeps typed lines,
* the panel is hidden while the queue is empty (so the committed UI snapshots
  do not change) and shows three items plus ``+N more`` otherwise.
"""

from __future__ import annotations

from types import SimpleNamespace

from langchain_core.messages import HumanMessage
from rich.console import Console

from tests.test_tui import _FakeProfile, _FakeRunner, _transcript_text, _until
from ziro.queue.session import SessionQueue
from ziro_cli.commands.builtins import is_safe_while_busy, register_builtins
from ziro_cli.commands.queue_cmds import (
    QUEUE_EMPTY,
    QUEUE_USAGE,
    STEER_USAGE,
    SUBAGENT_STEER_REFUSED,
    apply_queue,
    dropped_steers_notice,
    parse_steer,
)
from ziro_cli.commands.registry import CommandRegistry
from ziro_cli.main import _clear_switched_queue, _route_typed_line
from ziro_cli.tui.app import ZiroTUI
from ziro_cli.tui.queue_panel import QueuePanel
from ziro_cli.tui.widgets import ChatInput


def _console() -> Console:
    return Console(record=True, width=100)


class _ReplSession:
    """The slice of ``ChatSession`` the producer's routing and the switch read."""

    def __init__(self, *, thread_id: str = "t1", agent_id: str = "fake", graph: object = None) -> None:
        self.thread_id = thread_id
        self.profile = SimpleNamespace(agent_id=agent_id)
        self.graph = graph
        self.stops = 0

    def request_stop(self) -> bool:
        self.stops += 1
        return True


def _fill_old_thread(queue: SessionQueue) -> None:
    """Queue one of every kind, as if typed during the old thread's turn."""
    queue.put("steer", "old steer")
    queue.put("steer", "second steer")
    queue.put("reinvoke", HumanMessage("reinvoke"))
    queue.put("wake", HumanMessage("wake"))
    queue.put("message", "typed line")


# ---------------------------------------------------------------------------
# /steer
# ---------------------------------------------------------------------------


async def test_steer_mid_turn_queues_tui():
    """Mid-turn ``/steer`` queues for the running turn and says so."""
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True  # a turn runs
        app.query_one(ChatInput).value = "/steer fix the failing test"
        await pilot.press("enter")
        await pilot.pause()
        assert [(item.kind, item.payload) for item in app._queue.items()] == [
            ("steer", "fix the failing test"),
        ]
        assert "steer queued: fix the failing test" in _transcript_text(app)
        assert runner.runs == []  # the running turn is not disturbed

        # Turn end: the steer is the next item, and it runs as a plain message.
        app._busy = False
        app._drain_pending()
        await app.workers.wait_for_complete()
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert [human.content for human in runner.runs] == ["fix the failing test"]
        assert app._queue.items() == []


def test_steer_mid_turn_queues_repl():
    """The REPL producer queues a mid-turn ``/steer`` at once."""
    queue = SessionQueue()
    console = _console()
    session = _ReplSession()

    _route_typed_line(
        session, queue, console, "/steer check the tests", turn_running=True,  # type: ignore[arg-type]
    )

    assert [(item.kind, item.payload) for item in queue.items()] == [
        ("steer", "check the tests"),
    ]
    assert console.export_text(clear=False).strip() == "steer queued: check the tests"
    assert session.stops == 0


async def test_steer_idle_sends_message():
    """Idle ``/steer`` is a normal message: no item stays queued, no notice."""
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one(ChatInput).value = "/steer hello there"
        await pilot.press("enter")
        assert await _until(pilot, lambda: [h.content for h in runner.runs] == ["hello there"])
        assert app._queue.items() == []
        assert "steer queued" not in _transcript_text(app)


async def test_steer_idle_slash_text_reaches_turn():
    """Idle ``/steer`` never goes through command parsing: a leading ``/`` survives."""
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one(ChatInput).value = "/steer /etc/hosts is wrong"
        await pilot.press("enter")
        assert await _until(
            pilot, lambda: [h.content for h in runner.runs] == ["/etc/hosts is wrong"]
        )
        assert "Unknown command" not in _transcript_text(app)


async def test_steer_at_handle_not_supported():
    """An addressed steer is refused: nothing is queued and no turn starts."""
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True
        app.query_one(ChatInput).value = "/steer @scout check the logs"
        await pilot.press("enter")
        await pilot.pause()
        assert app._queue.items() == []
        assert SUBAGENT_STEER_REFUSED in _transcript_text(app)
        app._busy = False
        assert runner.runs == []

    # The same refusal, and the same line, through the REPL producer.
    queue = SessionQueue()
    console = _console()
    _route_typed_line(
        _ReplSession(), queue, console, "/steer @scout look", turn_running=True,  # type: ignore[arg-type]
    )
    assert queue.items() == []
    assert console.export_text(clear=False).strip() == SUBAGENT_STEER_REFUSED


def test_parse_steer_splits_only_a_leading_address():
    assert parse_steer("fix it") == (None, "fix it")
    assert parse_steer("  fix it  ") == (None, "fix it")
    assert parse_steer("@scout look") == ("scout", "look")
    assert parse_steer("@scout") == ("scout", "")
    assert parse_steer("mail me @scout") == (None, "mail me @scout")  # not leading: text
    assert parse_steer("") == (None, "")
    assert parse_steer("@") == (None, "@")


def test_steer_usage_when_the_text_is_empty():
    """An empty ``/steer`` answers the usage line and queues nothing."""
    queue = SessionQueue()
    console = _console()
    _route_typed_line(_ReplSession(), queue, console, "/steer", turn_running=True)  # type: ignore[arg-type]
    assert queue.items() == []
    assert console.export_text(clear=False).strip() == STEER_USAGE


# ---------------------------------------------------------------------------
# /queue
# ---------------------------------------------------------------------------


def test_queue_list_drop_edit_up():
    """The listing order, the 60-character cut, and every mutation answer."""
    queue = SessionQueue()
    wake = queue.put("wake", HumanMessage("wake line"))
    first = queue.put("message", "first typed line")
    second = queue.put("message", "second typed line")
    steer = queue.put("steer", "steer one")

    # Pop order: a steer first, then typed lines, then a wake; ids are the prefix.
    assert apply_queue(queue, "") == [
        f"{steer.id}  steer  steer one",
        f"{first.id}  message  first typed line",
        f"{second.id}  message  second typed line",
        f"{wake.id}  wake  wake line",
    ]
    assert apply_queue(queue, "  ") == apply_queue(queue, "")

    # edit / up / drop
    assert apply_queue(queue, f"edit {second.id} second, edited") == [f"edited {second.id}"]
    assert queue.items()[2].payload == "second, edited"
    assert apply_queue(queue, f"up {second.id}") == [f"moved {second.id} up"]
    assert [item.id for item in queue.items()] == [steer.id, second.id, first.id, wake.id]
    assert apply_queue(queue, f"drop {wake.id}") == [f"dropped {wake.id}"]
    assert [item.id for item in queue.items()] == [steer.id, second.id, first.id]

    # An unknown id, and a mutation that is missing its argument.
    assert apply_queue(queue, "drop 99") == ["no queued item 99"]
    assert apply_queue(queue, "drop abc") == ["no queued item abc"]
    assert apply_queue(queue, "edit 99 text") == ["no queued item 99"]
    assert apply_queue(queue, "up 99") == ["no queued item 99"]
    assert apply_queue(queue, "edit") == [QUEUE_USAGE]
    assert apply_queue(queue, f"edit {first.id}") == [QUEUE_USAGE]
    assert apply_queue(queue, "drop") == [QUEUE_USAGE]
    assert apply_queue(queue, "nonsense") == [QUEUE_USAGE]

    # An empty queue says so; the long text is shown as its first 60 characters.
    empty = SessionQueue()
    assert apply_queue(empty, "") == [QUEUE_EMPTY]
    long_text = "x" * 100
    long_item = empty.put("message", long_text)
    assert apply_queue(empty, "") == [f"{long_item.id}  message  {'x' * 60}"]


def test_queue_drop_all_keeps_the_in_flight_steer():
    """``drop all`` is every WAITING item; an in-flight steer belongs to the turn."""
    queue = SessionQueue()
    _fill_old_thread(queue)
    in_flight = next(item for item in queue.items() if item.kind == "steer")
    queue.begin_turn().take()  # both steers in flight
    # The typed line, the re-invoke and the wake are waiting: all three go.
    assert apply_queue(queue, "drop all") == ["dropped 3"]
    assert [(item.kind, item.in_flight) for item in queue.items()] == [
        ("steer", True),
        ("steer", True),
    ]
    # Dropping an in-flight steer by id answers like an unknown item: it stays.
    assert apply_queue(queue, f"drop {in_flight.id}") == [f"no queued item {in_flight.id}"]
    assert queue.count("steer") == 2


async def test_queue_runs_mid_turn_both_frontends():
    """``/queue`` lists while a turn runs, and adds no item to the queue."""
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True
        app._queue.put("message", "first line")
        app._queue.put("steer", "correction")
        app.query_one(ChatInput).value = "/queue"
        await pilot.press("enter")
        await pilot.pause()
        text = _transcript_text(app)
        assert "first line" in text and "correction" in text
        assert [item.kind for item in app._queue.items()] == ["steer", "message"]
        app._busy = False

    # REPL: the same rule through the producer's routing.
    queue = SessionQueue()
    queued = queue.put("message", "first line")
    console = _console()
    _route_typed_line(_ReplSession(), queue, console, "/queue", turn_running=True)  # type: ignore[arg-type]
    assert console.export_text(clear=False).strip() == f"{queued.id}  message  first line"  # type: ignore[union-attr]
    assert queue.count() == 1


def test_repl_agent_command_mid_turn_is_queued():
    """Every non-queue command typed mid-turn is a message item, not run at once."""
    graph = object()
    session = _ReplSession(graph=graph)
    queue = SessionQueue()
    console = _console()
    typed = ["/agent coder", "/model other", "/thread 2", "/new", "/fork 1"]
    for line in typed:
        _route_typed_line(session, queue, console, line, turn_running=True)  # type: ignore[arg-type]

    assert [item.payload for item in queue.items()] == typed
    assert all(item.kind == "message" for item in queue.items())
    assert session.graph is graph  # nothing swapped under the in-flight turn
    assert session.stops == 0
    assert console.export_text(clear=False).strip() == ""


def test_stop_still_runs_at_once_mid_turn():
    """``/stop`` keeps its at-once path beside the two new ones."""
    queue = SessionQueue()
    console = _console()
    session = _ReplSession()
    _route_typed_line(session, queue, console, "/stop", turn_running=True)  # type: ignore[arg-type]
    assert session.stops == 1
    assert queue.items() == []
    assert console.export_text(clear=False).strip() == "■ stopping…"


# ---------------------------------------------------------------------------
# Switches drop the old thread's work
# ---------------------------------------------------------------------------


async def test_thread_switch_clears_steers():
    """A thread switch drops steers, re-invokes and wakes; typed lines stay."""
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        _fill_old_thread(app._queue)

        async def _to_other_thread() -> None:
            runner.switch_thread("t2")

        await app._switch_worker(_to_other_thread(), "thread → t2", clear=True)
        await pilot.pause()
        assert [item.payload for item in app._queue.items()] == ["typed line"]
        assert dropped_steers_notice(2) in _transcript_text(app)

    # The REPL's equivalent point: the same clear, the same line.
    queue = SessionQueue()
    _fill_old_thread(queue)
    console = _console()
    session = SimpleNamespace(thread_id="t2", profile=SimpleNamespace(agent_id="fake"))
    _clear_switched_queue(
        queue, console, session, thread_before="t1", agent_before="fake",  # type: ignore[arg-type]
    )
    assert [item.payload for item in queue.items()] == ["typed line"]
    assert console.export_text(clear=False).strip() == "dropped 2 queued steer(s)"


async def test_thread_arg_switch_clears_steers(monkeypatch):
    """`/thread <id>` resumes through its own path (not `_switch_worker`), both at
    once and deferred to the turn end: it drops the old thread's steers too."""
    monkeypatch.setattr(
        "ziro.state.threads_index.threads_for",
        lambda user_id, flavour=None: [("t-other", {"title": "old chat", "agent": "fake"})],
    )
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        _fill_old_thread(app._queue)
        assert await app._handle_command("/thread t-other") is True
        await pilot.pause()
        assert runner.thread_id == "t-other"
        assert [item.payload for item in app._queue.items()] == ["typed line"]
        assert dropped_steers_notice(2) in _transcript_text(app)

        # deferred: queued mid-turn, applied by the turn-end drain
        _fill_old_thread(app._queue)
        app._busy = True
        monkeypatch.setattr(
            "ziro.state.threads_index.threads_for",
            lambda user_id, flavour=None: [("t3", {"title": "third", "agent": "fake"})],
        )
        assert await app._handle_command("/thread t3") is True
        app._busy = False
        await app._drain_deferred_actions()
        await pilot.pause()
        assert runner.thread_id == "t3"
        assert [item.payload for item in app._queue.items()] == ["typed line", "typed line"]


async def test_agent_switch_clears_steers():
    """An agent switch keeps the thread id, so the clear keys on the agent too."""
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        _fill_old_thread(app._queue)

        async def _to_other_agent() -> None:
            runner.profile = _FakeProfile(agent_id="other")  # the thread id stays "t1"

        await app._switch_worker(_to_other_agent(), "agent → other", clear=True)
        await pilot.pause()
        assert [item.payload for item in app._queue.items()] == ["typed line"]
        assert "dropped 2 queued steer(s)" in _transcript_text(app)

    queue = SessionQueue()
    _fill_old_thread(queue)
    console = _console()
    session = SimpleNamespace(thread_id="t1", profile=SimpleNamespace(agent_id="other"))
    _clear_switched_queue(
        queue, console, session, thread_before="t1", agent_before="fake",  # type: ignore[arg-type]
    )
    assert [item.payload for item in queue.items()] == ["typed line"]
    assert console.export_text(clear=False).strip() == "dropped 2 queued steer(s)"


async def test_a_switch_that_changes_nothing_keeps_the_steers():
    """``/model`` and ``/think`` reuse the switch path: no thread, no agent, no clear."""
    runner = _FakeRunner(reply="ok")
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._queue.put("steer", "keep me")

        async def _same_session() -> None:
            runner.active_model = "another-model"

        await app._switch_worker(_same_session(), "model → another-model", clear=False)
        await pilot.pause()
        assert [item.payload for item in app._queue.items()] == ["keep me"]
        assert "dropped" not in _transcript_text(app)

    queue = SessionQueue()
    queue.put("steer", "keep me")
    console = _console()
    session = SimpleNamespace(thread_id="t1", profile=SimpleNamespace(agent_id="fake"))
    _clear_switched_queue(
        queue, console, session, thread_before="t1", agent_before="fake",  # type: ignore[arg-type]
    )
    assert queue.count("steer") == 1
    assert console.export_text(clear=False).strip() == ""


# ---------------------------------------------------------------------------
# The panel
# ---------------------------------------------------------------------------


async def test_panel_hidden_when_empty():
    """Empty queue: the panel is hidden (so existing snapshots do not change).

    Not a snapshot test: it asserts the widget's own state, which is what keeps
    the committed baselines byte-identical on a platform where they can run.
    """
    app = ZiroTUI(_FakeRunner(reply="ok"))
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = app.query_one(QueuePanel)
        assert panel.display is False
        assert panel.last_text == ""

        for n in range(5):
            app._queue.put("message", f"typed line {n}")
        await pilot.pause()
        assert panel.display is True
        assert panel.last_text.splitlines() == [
            "1  message  typed line 0",
            "2  message  typed line 1",
            "3  message  typed line 2",
            "+2 more",
        ]

        app._queue.clear({"message"})
        await pilot.pause()
        assert panel.display is False
        assert panel.last_text == ""


async def test_panel_reads_the_queue_typed_before_the_shell_mounts():
    """Boot mode queues input before there is a DOM: no raise, and the panel
    picks the queue up when it mounts."""
    app = ZiroTUI()  # boot mode: no runner, no widgets yet
    app._queue.put("message", "typed during boot")  # must not raise
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = app.query_one(QueuePanel)
        assert panel.display is True
        assert "typed during boot" in panel.last_text


# ---------------------------------------------------------------------------
# The registry surface (help + suggestions) and the busy allowlist
# ---------------------------------------------------------------------------


def test_steer_and_queue_are_registered_for_help_and_safe_while_busy():
    registry = CommandRegistry()
    register_builtins(registry)
    for name in ("steer", "queue"):
        command = registry.get(name)
        assert command is not None and command.interactive_only is True
        assert command.category == "session"
    assert is_safe_while_busy("/steer hello") is True
    assert is_safe_while_busy("/queue") is True
    assert is_safe_while_busy("/queue drop 2") is True


async def test_repl_usage_runs_during_a_turn(monkeypatch, capsys, tmp_path):
    import asyncio

    from tests.test_plugins_runner_wiring import _repl_stack
    from tests.test_runner import _StubGraph
    from ziro_cli import main, repl_input

    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    _repl_stack(monkeypatch, [])
    started, release = asyncio.Event(), asyncio.Event()
    queued = []
    put = SessionQueue.put
    invoke = _StubGraph.ainvoke
    observed = []

    def track(self, kind, payload, **kwargs):
        queued.append(payload)
        return put(self, kind, payload, **kwargs)

    async def hold(self, *args, **kwargs):
        started.set()
        await release.wait()
        return await invoke(self, *args, **kwargs)

    lines = iter(["hello", "/usage today", "/quit"])

    async def read(self):
        line = next(lines, None)
        if line == "/usage today":
            await started.wait()
        if line == "/quit":
            observed.append(capsys.readouterr().out)
            release.set()
        if line is None:
            raise EOFError
        return line

    monkeypatch.setattr(SessionQueue, "put", track)
    monkeypatch.setattr(_StubGraph, "ainvoke", hold)
    monkeypatch.setattr(repl_input.ReplInput, "aread_chat_line", read)
    await asyncio.wait_for(main.chat("u"), timeout=30)
    assert "/usage today" not in queued
    assert "No usage recorded" in observed[0]
