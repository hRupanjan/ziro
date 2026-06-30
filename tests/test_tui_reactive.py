"""Pilot tests: posting a message mutates the store AND repaints the bound widget."""
from __future__ import annotations

from app.tui.app import DeepAgentTUI
from app.tui.messages import SessionSwitched, StateChanged
from app.tui.widgets import SidePane, StatusFooter
# Reuse the fake runner from the main TUI test module.
from tests.test_tui import _FakeRunner


async def test_state_changed_message_updates_sidepane_via_store():
    app = DeepAgentTUI(_FakeRunner())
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


async def test_session_switched_message_updates_footer_via_store():
    app = DeepAgentTUI(_FakeRunner())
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
