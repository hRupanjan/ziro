"""/new + the in-chat picker's '+ New thread' row (2026-07-15 design)."""

from __future__ import annotations

from typing import Any

from textual.app import App, ComposeResult
from textual.widgets import Static

from ziro_cli.onboarding.flow import BACK, NEW
from ziro_cli.tui.screens.pickers import ThreadPickerScreen

_ROWS: list[tuple[str, dict]] = [
    ("u1_default_aaa", {"title": "First thread", "agent": "default", "last_at": ""}),
    ("u1_default_bbb", {"title": "Second thread", "agent": "default", "last_at": ""}),
]


def _host(screen: ThreadPickerScreen) -> App:
    """Minimal host App so a ModalScreen can be pushed (mirrors test_mcp_panel.py)."""

    class Host(App):
        result: Any = "__unset__"

        def compose(self) -> ComposeResult:
            yield Static("host")

        def on_mount(self) -> None:
            def _done(r: Any) -> None:
                self.result = r

            self.push_screen(screen, _done)

    return Host()


async def test_new_row_dismisses_new_sentinel():
    # "+ New thread" is the first row and starts highlighted.
    #
    # What this pins, and what it doesn't: pickers.py's `_NEW` is now `_NEW = NEW`
    # (the SAME object as ziro_cli.onboarding.flow.NEW), not an independently-declared
    # "__new__" literal that happened to share a value by coincidence. Because of
    # that, the special-case branch in on_option_list_option_selected (`NEW if
    # event.option.id == self._NEW else str(event.option.id)`) is now
    # mathematically equivalent to unconditionally dismissing `str(event.option.id)`
    # for THIS row — verified by temporarily deleting the special case and
    # confirming this test still passed (see nt-task-1-report.md; a genuinely
    # equivalent mutation, not a coverage gap, since collapsing the shadow constant
    # is exactly what makes _NEW and NEW unable to silently diverge). So the `is`
    # check below is the real pin: it fails if `_NEW` is ever redefined as a fresh,
    # differently-valued literal (reintroducing the original coincidence bug).
    # test_real_row_dismisses_thread_id pins the complementary case — a REAL row's
    # id passes through dismiss() unchanged.
    app = _host(ThreadPickerScreen(_ROWS, allow_new=True, esc_starts_new=False))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert app.result == NEW
        assert app.result is NEW


async def test_real_row_dismisses_thread_id():
    app = _host(ThreadPickerScreen(_ROWS, allow_new=True, esc_starts_new=False))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("down")   # off "+ New thread" onto the first real row
        await pilot.press("enter")
        await pilot.pause()
        assert app.result == "u1_default_aaa"


async def test_esc_cancels_when_esc_starts_new_false():
    # In-chat: Esc must KEEP the current thread → None, never NEW.
    app = _host(ThreadPickerScreen(_ROWS, allow_new=True, esc_starts_new=False))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert app.result is None


async def test_esc_starts_new_when_flag_set():
    # Launch: Esc means "+ New thread" (today's behavior), now spelled NEW.
    app = _host(ThreadPickerScreen(_ROWS, allow_new=True, esc_starts_new=True))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert app.result == NEW


async def test_ctrl_b_dismisses_back():
    app = _host(ThreadPickerScreen(_ROWS, allow_new=True, esc_starts_new=False))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("ctrl+b")
        await pilot.pause()
        assert app.result == BACK


async def test_hint_tracks_esc_semantics_not_allow_new():
    # The hint must not lie: allow_new=True + esc_starts_new=False → "Esc to cancel".
    app = _host(ThreadPickerScreen(_ROWS, allow_new=True, esc_starts_new=False))
    async with app.run_test() as pilot:
        await pilot.pause()
        hint = str(app.screen.query_one("#pick-hint", Static).render())
        assert "cancel" in hint.lower()
        assert "new thread" not in hint.lower()


async def test_allow_new_false_hides_row():
    app = _host(ThreadPickerScreen(_ROWS, allow_new=False, esc_starts_new=False))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        # No "+ New thread" row → the first row IS a real thread.
        assert app.result == "u1_default_aaa"


async def test_esc_starts_new_by_default_at_launch():
    """Binding constraint: the launch picker's DEFAULTS must reproduce today —
    Esc starts a fresh thread. Every other test passes esc_starts_new explicitly,
    so without this the default resolution is unpinned (a False default passed
    the whole suite)."""
    app = _host(ThreadPickerScreen(_ROWS))   # no flags — launch defaults
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert app.result == NEW


# --------------------------------------------------------------------------- #
# In-chat picker: the row exists and starts a fresh thread
# --------------------------------------------------------------------------- #


async def test_in_chat_picker_offers_new_row_and_starts_fresh(monkeypatch, tmp_path):
    """/thread (no arg) in-chat must offer '+ New thread' and mint a thread when
    it is chosen — the gap this feature closes (the row used to be suppressed)."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    from ziro_cli.tui.app import ZiroTUI
    from tests.test_tui import _FakeRunner

    from ziro.state import threads_index as ti

    # _FakeRunner defaults: user_id="u1", thread_id="t1", flavour=None.
    ti.record_turn("u1_default_aaa", "u1", "default", "hi", flavour=None)

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/thread")
        await pilot.pause()
        assert isinstance(app.screen, ThreadPickerScreen)
        await pilot.press("enter")   # "+ New thread"
        await pilot.pause()
        await pilot.pause()
        assert app.runner.new_thread_calls == 1


async def test_in_chat_picker_esc_keeps_current_thread(monkeypatch, tmp_path):
    """Esc must NOT mint a thread in-chat — the regression the esc_starts_new
    split exists to prevent."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    from ziro_cli.tui.app import ZiroTUI
    from tests.test_tui import _FakeRunner

    from ziro.state import threads_index as ti

    ti.record_turn("u1_default_aaa", "u1", "default", "hi", flavour=None)

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/thread")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert app.runner.new_thread_calls == 0


# --------------------------------------------------------------------------- #
# /new + Ctrl+N in the TUI
# --------------------------------------------------------------------------- #


async def test_slash_new_starts_fresh_thread():
    from ziro_cli.tui.app import ZiroTUI
    from tests.test_tui import _FakeRunner

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        handled = await app._handle_command("/new")
        await pilot.pause()
        assert handled is True
        assert app.runner.new_thread_calls == 1


async def test_ctrl_n_starts_fresh_thread():
    from ziro_cli.tui.app import ZiroTUI
    from tests.test_tui import _FakeRunner

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("ctrl+n")
        await pilot.pause()
        await pilot.pause()
        assert app.runner.new_thread_calls == 1


async def test_ctrl_n_inert_under_modal():
    """Ctrl+N must be a no-op while a modal (e.g. the skills panel) is on top.

    The `ctrl+n` Binding in app.py is deliberately declared WITHOUT
    priority=True (see the comment there): a non-priority binding is excluded
    from a pushed ModalScreen's binding chain, and that exclusion is the ONLY
    thing making Ctrl+N inert under a modal — `check_action` returns True
    unconditionally for "new_thread", so there is no secondary guard. If
    someone later adds priority=True (e.g. to make Ctrl+N reach the app while
    the suggestion popup is open, mirroring the tab/up/down priority bindings
    a few lines above), Ctrl+N would start minting fresh threads out from
    under an open approval modal while a turn is parked on an interrupt — and
    the rest of the suite would keep passing. This test is the only thing
    that would catch that regression.
    """
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.skills_panel import SkillsModal
    from tests.test_tui import _FakeRunner

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app.push_screen(SkillsModal([]))
        await pilot.pause()
        await pilot.press("ctrl+n")
        await pilot.pause()
        await pilot.pause()
        assert app.runner.new_thread_calls == 0


async def test_ctrl_n_inert_while_engine_booting():
    """F26: engine-bound keys must no-op before the runner is attached
    (_launch_tui constructs ZiroTUI(runner=None) and attaches later)."""
    from ziro_cli.tui.app import ZiroTUI

    app = ZiroTUI(None)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("ctrl+n")   # must not raise
        await pilot.pause()


# --------------------------------------------------------------------------- #
# Busy mid-turn: the deferred path (Task 6 regression coverage)
# --------------------------------------------------------------------------- #


async def test_mid_busy_new_thread_defers_then_applies_on_drain():
    """action_new_thread() is the shared entry point behind /new, Ctrl+N, the
    picker's '+ New thread' row, and /thread new — so ONE test here covers all
    four. While busy the thread must NOT be minted yet (only queued); after the
    turn-end drain it must be minted AND the completion notice must appear in
    the transcript. That second assertion is the regression: Task 6 removed
    _start_new_thread()'s own notice (correctly, since it duplicated the idle
    path's), but the deferred drain (_drain_deferred_actions) calls the queued
    factory directly, bypassing _switch_worker — the ONE place that writes the
    completion notice — so a mid-turn /new used to finish in total silence."""
    from ziro_cli.tui.app import ZiroTUI
    from tests.test_tui import _FakeRunner, _transcript_text

    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._busy = True

        handled = await app._handle_command("/new")
        await pilot.pause()

        assert handled is True
        assert runner.new_thread_calls == 0             # NOT minted yet
        text = _transcript_text(app).lower()
        assert "queued" in text
        assert "starts when this turn finishes" in text
        assert len(app._deferred_actions) == 1

        # Turn-end boundary.
        app._busy = False
        await app._drain_deferred_actions()
        await pilot.pause()

        assert runner.new_thread_calls == 1              # minted now
        assert "fresh thread" in _transcript_text(app).lower()  # the bug: was silent
        assert app._deferred_actions == []
        assert app._busy is False


# --------------------------------------------------------------------------- #
# TurnRunner bash-session cleanup (leaving a thread closes its bash session)
# --------------------------------------------------------------------------- #


def _closes(monkeypatch) -> list[str]:
    """Record close_bash_session(thread_id) calls."""
    closed: list[str] = []
    monkeypatch.setattr("ziro.tools.shell.close_bash_session", closed.append)
    return closed


def test_new_thread_closes_outgoing_bash_session(monkeypatch):
    from tests.test_runner_coupling import _runner

    closed = _closes(monkeypatch)
    r = _runner(monkeypatch)
    outgoing = r.thread_id
    r.new_thread()
    assert closed == [outgoing]
    assert r.thread_id != outgoing


def test_switch_thread_closes_outgoing_bash_session(monkeypatch):
    from tests.test_runner_coupling import _runner

    closed = _closes(monkeypatch)
    r = _runner(monkeypatch)
    outgoing = r.thread_id
    r.switch_thread("u_default_bbbb2222")
    assert closed == [outgoing]


def test_switch_user_closes_via_new_thread(monkeypatch):
    """Transitive coverage: switch_user/rebuild_for_user funnel through
    new_thread, so they need no explicit call of their own."""
    from tests.test_runner_coupling import _runner

    monkeypatch.setattr("ziro.state.users.touch_user", lambda uid: None)
    closed = _closes(monkeypatch)
    r = _runner(monkeypatch)
    outgoing = r.thread_id
    r.switch_user("u2")
    assert closed == [outgoing]


async def test_delete_thread_closes_the_deleted_threads_session(monkeypatch):
    """Deleting a NON-current thread must still kill its bash session — the
    thread is permanently gone, so nothing will ever reclaim it."""
    from tests.test_runner_coupling import _runner

    async def _fake_del(tid, checkpointer=None, store=None):
        return True

    monkeypatch.setattr("ziro.memory.checkpointer.delete_thread", _fake_del)
    closed = _closes(monkeypatch)
    r = _runner(monkeypatch)
    await r.delete_thread("u_default_OTHER")
    # Exactly one close: the deleted thread's, and NOT the current thread's too.
    assert closed == ["u_default_OTHER"]


async def test_delete_thread_current_thread_closes_bash_session_twice_benignly(monkeypatch):
    """Deleting the CURRENT thread closes its bash session twice: once
    explicitly for the deleted id, and once via new_thread() (which itself
    calls _close_bash_session() reading self.thread_id BEFORE it is
    reassigned — still the same, just-deleted id). This double-close is
    deliberate and benign, not a bug to "fix": close_bash_session is a
    ``_SESSIONS.pop(tid, None)``, so the second call is a no-op, and
    ``PersistentBashSession.close`` is independently idempotent."""
    from tests.test_runner_coupling import _runner

    async def _fake_del(tid, checkpointer=None, store=None):
        return True

    monkeypatch.setattr("ziro.memory.checkpointer.delete_thread", _fake_del)
    closed = _closes(monkeypatch)
    r = _runner(monkeypatch)
    current = r.thread_id
    await r.delete_thread(current)
    assert closed == [current, current]
    assert r.thread_id != current


async def test_chat_session_delete_thread_closes_the_deleted_threads_session(monkeypatch):
    """ChatSession.delete_thread (commit 3443740) gained the same close-the-
    deleted-thread's-bash-session cleanup TurnRunner.delete_thread already
    had — mirrors test_delete_thread_closes_the_deleted_threads_session above,
    for the ChatSession driver."""
    from tests.test_commands import make_session

    async def _fake_del(tid, checkpointer=None, store=None):
        return True

    monkeypatch.setattr("ziro.memory.checkpointer.delete_thread", _fake_del)
    closed = _closes(monkeypatch)
    s = make_session()
    current = s.thread_id
    ok = await s.delete_thread("u1_researcher_OTHER")

    assert ok is True
    assert closed == ["u1_researcher_OTHER"]
    assert s.thread_id == current  # unchanged — not the current thread


# --------------------------------------------------------------------------- #
# Empty-threads hint: /thread must not be a dead end
# --------------------------------------------------------------------------- #


async def test_empty_thread_list_points_at_slash_new(monkeypatch, tmp_path):
    """With no indexed threads, /thread must not be a dead end — it points at
    /new rather than opening a one-row picker."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    from ziro_cli.tui.app import ZiroTUI
    from tests.test_tui import _FakeRunner, _transcript_text

    # No record_turn call → this user has no indexed threads.
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/thread")
        await pilot.pause()
        # No picker pushed — just a hint naming /new.
        assert not isinstance(app.screen, ThreadPickerScreen)
        assert "/new" in _transcript_text(app)


# --------------------------------------------------------------------------- #
# Headless /new: interactive-only, must not burn an LLM call (chat_once)
# --------------------------------------------------------------------------- #


def test_new_is_interactive_only_in_chat_once():
    """Before /new existed, chat_once returned a clean "unknown command" error
    for it. Registering /new WITHOUT interactive_only would let it fall
    through chat_once.run()'s prefix branches (none match "new") straight to
    ``message = rest.strip()`` — i.e. a real turn with an EMPTY prompt against
    the existing thread, silently burning an LLM call and minting nothing.
    interactive_only=True must keep /new rejected the same way /help /img
    /clear /save /quit already are."""
    import asyncio

    from ziro_cli.cli import chat_once

    result = asyncio.run(chat_once.run("u1", "/new", "EXISTING_T"))
    assert result == {
        "error": "/new is interactive-only (not supported in single-shot)",
        "thread_id": "EXISTING_T",
    }


def test_new_with_trailing_text_is_also_interactive_only_in_chat_once():
    """Same as above with trailing text — /new takes no argument, but the
    interactive-only gate must fire before any argument handling."""
    import asyncio

    from ziro_cli.cli import chat_once

    result = asyncio.run(chat_once.run("u1", "/new foo", "EXISTING_T"))
    assert result == {
        "error": "/new is interactive-only (not supported in single-shot)",
        "thread_id": "EXISTING_T",
    }
