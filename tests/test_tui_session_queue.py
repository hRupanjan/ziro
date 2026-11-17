"""F58 Task 5a: the TUI runs on one ``SessionQueue``, with no behaviour change.

The queue replaces the three pending lists (``_pending_input``,
``_pending_reinvokes``, ``_pending_wakes``) and gains the message cap the TUI
never had. These tests pin the parts of that swap the ported TUI tests do not:

* a failed item stops the drain and leaves the rest queued (spec 4.2),
* a full queue keeps the typed line in the input box (spec revision 6),
* boot mode queues typed lines under the default cap, with no runner or profile,
* a popped ``steer`` runs as a plain message, never as a slash command.
"""

from __future__ import annotations

from tests.test_tui import _FakeRunner, _transcript_text
from ziro_cli.tui.app import ZiroTUI
from ziro_cli.tui.widgets import ChatInput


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
