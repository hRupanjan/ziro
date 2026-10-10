"""Pilot tests: posting a message mutates the store AND repaints the bound widget."""
from __future__ import annotations

from ziro_cli.tui.app import ZiroTUI
from ziro_cli.tui.messages import SessionSwitched, StateChanged
from ziro_cli.tui.widgets import HeaderBar, SidePane, StatusFooter
# Reuse the fake runner from the main TUI test module.
from tests.test_tui import _FakeRunner


async def test_state_changed_message_updates_sidepane_via_store():
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app.post_message(StateChanged(
            todos=[{"content": "do X", "status": "in_progress"}],
            active_tools=["rag:search_rag"], used_tokens=1234,
        ))
        await pilot.pause()
        assert app.store.todos[0]["content"] == "do X"
        assert app.store.used_tokens == 1234
        side = app.query_one(SidePane)
        assert "do X" in side.last_text            # widget repainted from the store
        assert "rag:search_rag" in side.last_text


async def test_session_switched_message_updates_footer_via_store(monkeypatch):
    # The footer's thread segment is gated by the show_thread_in_footer pref
    # (default OFF); opt in so this test still verifies thread → footer propagation.
    monkeypatch.setattr("ziro_cli.tui.widgets.get_show_thread_in_footer", lambda: True)
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app.post_message(SessionSwitched(
            agent_name="Researcher", agent_id="researcher",
            model="anthropic/claude-x", thread="t9", effort="high",
        ))
        await pilot.pause()
        assert app.store.agent_name == "Researcher"
        footer = app.query_one(StatusFooter)
        assert "Researcher" in footer.last_text
        assert "t9" in footer.last_text


async def test_header_shows_the_active_flavour():
    """The flavour is surfaced in the top HeaderBar (flavour › agent / model)."""
    app = ZiroTUI(_FakeRunner(flavour="research"))
    async with app.run_test() as pilot:
        await pilot.pause()
        # _refresh_footer (run on mount) posts the flavour through the store.
        assert app.store.flavour == "research"
        header = app.query_one(HeaderBar)
        assert "research" in header.last_text
        # A flavour-less session shows no badge (backward-compatible).
        app.post_message(SessionSwitched(
            agent_name="A", agent_id="a", model="m", thread="t", effort="off",
        ))
        await pilot.pause()
        assert app.store.flavour == ""
        assert "›" not in app.query_one(HeaderBar).last_text
