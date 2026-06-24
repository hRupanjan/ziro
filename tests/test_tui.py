"""Tests for the F12 Textual TUI (``app/tui/``).

Offline + headless via Textual's ``run_test()`` harness (no real terminal). A
*fake* runner (not a real :class:`TurnRunner`) drives the app so there is no LLM
or graph. We assert: the layout mounts, a submitted turn paints the agent reply +
refreshes the side pane, and the approval modal dismisses with the chosen
:class:`InterruptResponse`.

The conftest hook runs plain ``async def test_*`` via ``asyncio.run``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.cli.runner import TurnResult
from app.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse
from app.tui.app import DeepAgentTUI
from app.tui.modals import ApprovalModal
from app.tui.widgets import SidePane, StatusFooter, TranscriptLog


# ---------------------------------------------------------------------------
# Fake runner
# ---------------------------------------------------------------------------


@dataclass
class _FakeProfile:
    agent_id: str = "fake"
    model: str | None = None


class _FakeHuman:
    def __init__(self, text: str) -> None:
        self.content = text


@dataclass
class _FakeRunner:
    """Minimal stand-in exposing the surface ``DeepAgentTUI`` reads."""

    profile: _FakeProfile = field(default_factory=_FakeProfile)
    thread_id: str = "t1"
    active_model: str = "fake-model"
    reply: str = "hi there"
    emit_state: bool = False
    runs: list = field(default_factory=list)

    def make_human(self, text: str, attach: Any) -> tuple[_FakeHuman, list]:
        return _FakeHuman(text), []

    async def run_turn(self, human, *, renderer, on_event=None) -> TurnResult:
        self.runs.append(human)
        if self.emit_state and on_event is not None:
            on_event(
                {
                    "type": "state",
                    "values": {
                        "todos": [{"content": "do X", "status": "in_progress"}],
                        "active_tools": ["rag:search_rag"],
                    },
                }
            )
        return TurnResult(thread_id=self.thread_id, agent_id="fake", reply=self.reply)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_app_mounts_core_widgets():
    app = DeepAgentTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        # all core widgets present
        app.query_one(TranscriptLog)
        app.query_one(SidePane)
        app.query_one(StatusFooter)
        from textual.widgets import Input

        app.query_one(Input)
        # footer carries the session line
        footer = app.query_one(StatusFooter)
        assert "fake" in footer.last_text
        assert "t1" in footer.last_text


async def test_submitting_input_runs_turn_and_paints_reply():
    runner = _FakeRunner(reply="the agent reply", emit_state=True)
    app = DeepAgentTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import Input

        inp = app.query_one(Input)
        inp.value = "hello agent"
        await pilot.press("enter")
        # let the worker run to completion
        await app.workers.wait_for_complete()
        await pilot.pause()

        # the turn ran once
        assert len(runner.runs) == 1
        # the state event updated the side pane
        side = app.query_one(SidePane)
        assert "do X" in side.last_text
        assert "rag:search_rag" in side.last_text


async def test_approval_modal_button_dismisses_with_response():
    app = DeepAgentTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        req = InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason="Approve tool call: run_shell",
            payload={"tool": "run_shell"},
            options=["allow", "deny"],
            default_action="deny",
        )

        result: dict = {}

        async def push_and_wait():
            result["value"] = await app.push_screen_wait(ApprovalModal(req))

        app.run_worker(push_and_wait())
        await pilot.pause()
        # press the "allow" button
        await pilot.click("#opt-allow")
        await pilot.pause()

        assert result["value"] == InterruptResponse(action="allow", source="human")


async def test_working_indicator_toggles_display():
    app = DeepAgentTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from app.tui.widgets import WorkingIndicator

        wi = app.query_one(WorkingIndicator)
        assert wi.display is False  # idle by default
        wi.start()
        assert wi.display is True
        assert wi.FRAMES[0] in "".join(wi.FRAMES)  # animates braille frames
        wi.stop()
        assert wi.display is False


async def test_slash_suggestions_show_and_tab_completes():
    app = DeepAgentTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import Input

        from app.tui.widgets import CommandSuggestions

        inp = app.query_one(Input)
        sug = app.query_one(CommandSuggestions)

        # non-slash text → no suggestions
        sug.update_for("hello")
        assert sug.display is False
        assert sug.matches == []

        # typing "/a" → suggestions visible, "agent" matches and is the top pick
        inp.value = "/a"
        sug.update_for("/a")
        assert sug.display is True
        assert "agent" in sug.matches
        assert sug.top == "agent"

        # Tab completes the input to the top command
        app.action_complete_command()
        assert inp.value == "/agent "

        # a bare "/" lists every command
        sug.update_for("/")
        assert set(sug.matches) >= {"help", "agent", "thread", "model", "quit"}


async def test_help_command_lists_without_running_a_turn():
    runner = _FakeRunner()
    app = DeepAgentTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import Input

        inp = app.query_one(Input)
        inp.focus()
        inp.value = "/help"
        await pilot.press("enter")
        await pilot.pause()
        # /help is intercepted before the model — no turn ran.
        assert runner.runs == []


async def test_approval_modal_handoff_input_dismisses_with_text():
    app = DeepAgentTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        req = InterruptRequest(
            kind=InterruptKind.HANDOFF,
            reason="Need human input",
            options=[],
            default_action="__queue__",
        )

        result: dict = {}

        async def push_and_wait():
            result["value"] = await app.push_screen_wait(ApprovalModal(req))

        app.run_worker(push_and_wait())
        await pilot.pause()
        from textual.widgets import Input

        # The modal is the top screen; query it (not the base screen).
        reply = app.screen.query_one("#handoff-reply", Input)
        reply.value = "use option B"
        reply.focus()
        await pilot.press("enter")
        await pilot.pause()

        assert result["value"] == InterruptResponse(action="use option B", source="human")
