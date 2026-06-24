"""DeepAgent terminal UI (Textual) — F12.

A thin front-end over :class:`app.cli.runner.TurnRunner`: read input →
``run_turn`` with an async approval-modal renderer + an event sink → paint the
transcript, side pane (todos + active tools), and status footer.

The turn runs in an exclusive Textual worker so the UI stays responsive; the
approval modal uses ``push_screen_wait`` (yields to the event loop, never freezes
the UI), and stream events refresh the widgets incrementally.
"""

from __future__ import annotations

from typing import Any

from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Input

from app.cli.runner import TurnRunner
from app.graph.interrupts import InterruptRequest, InterruptResponse
from app.tui.modals import ApprovalModal
from app.tui.widgets import SidePane, StatusFooter, TranscriptLog


class DeepAgentTUI(App):
    """The DeepAgent Textual application."""

    CSS_PATH = "styles.tcss"
    BINDINGS = [
        ("ctrl+c", "quit", "Quit"),
        ("ctrl+l", "clear", "Clear"),
    ]

    def __init__(self, runner: TurnRunner) -> None:
        super().__init__()
        self.runner = runner
        self._busy = False

    def compose(self) -> ComposeResult:
        with Horizontal():
            with Vertical(id="main"):
                yield TranscriptLog(id="transcript")
                yield Input(
                    placeholder="Message (use /img <path> to attach)…", id="prompt"
                )
            yield SidePane(id="side")
        yield StatusFooter(id="footer")

    def on_mount(self) -> None:
        footer = self.query_one(StatusFooter)
        footer.set_session(
            agent=self.runner.profile.agent_id,
            thread=self.runner.thread_id,
            model=self.runner.profile.model or "env default",
        )
        self.query_one(SidePane).update_state([], [])
        self.query_one(Input).focus()

    def action_clear(self) -> None:
        self.query_one(TranscriptLog).clear()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text or self._busy:
            return
        event.input.value = ""

        # Minimal inline command handling — no full registry this phase.
        if text == "/quit":
            self.exit()
            return
        if text == "/clear":
            self.query_one(TranscriptLog).clear()
            return

        human, _paths = self.runner.make_human(text, attach=None)
        self.query_one(TranscriptLog).add_user(text)
        self._busy = True
        self.run_worker(self._drive(human), exclusive=True)

    async def _drive(self, human: Any) -> None:
        try:
            res = await self.runner.run_turn(
                human, renderer=self._approve, on_event=self._on_event
            )
            self.query_one(TranscriptLog).add_agent(res.reply)
        except Exception as exc:  # surface, never wedge the UI
            self.query_one(TranscriptLog).write(f"[bold red]error:[/bold red] {exc}")
        finally:
            self._busy = False

    def _on_event(self, ev: dict) -> None:
        """Stream sink → incremental paint.

        The turn runs in an async worker on the app's event loop, so widget
        mutation is already on the UI thread — call the widgets directly.
        """
        kind = ev.get("type")
        if kind == "token":
            self.query_one(TranscriptLog).stream_token(ev.get("chunk"))
        elif kind == "state":
            values = ev.get("values") or {}
            self.query_one(SidePane).update_state(
                values.get("todos", []), values.get("active_tools", [])
            )
            self.query_one(StatusFooter).update_usage(values)

    async def _approve(self, req: InterruptRequest) -> InterruptResponse:
        """The interrupt renderer: push a modal, await the human's choice."""
        return await self.push_screen_wait(ApprovalModal(req))


def run_tui(runner: TurnRunner) -> None:
    """Synchronous launcher (assumes ``runner.session()`` already entered)."""
    DeepAgentTUI(runner).run()
