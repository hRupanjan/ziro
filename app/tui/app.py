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
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Input

from app.cli.runner import TurnRunner
from app.commands.builtins import register_builtins
from app.commands.registry import CommandRegistry
from app.graph.interrupts import InterruptRequest, InterruptResponse
from app.tui.modals import ApprovalModal
from app.tui.widgets import (
    CommandSuggestions,
    SidePane,
    StatusFooter,
    TranscriptLog,
    WorkingIndicator,
)


class DeepAgentTUI(App):
    """The DeepAgent Textual application."""

    CSS_PATH = "styles.tcss"
    BINDINGS = [
        ("ctrl+c", "quit", "Quit"),
        ("ctrl+l", "clear", "Clear"),
        # Priority so Tab completes a /command before Input's focus traversal.
        Binding("tab", "complete_command", "Complete", show=False, priority=True),
    ]

    def __init__(self, runner: TurnRunner) -> None:
        super().__init__()
        self.runner = runner
        self._busy = False
        # The same command surface the REPL ships, used for /-suggestions + /help.
        self.commands = CommandRegistry()
        register_builtins(self.commands)

    def compose(self) -> ComposeResult:
        with Horizontal():
            with Vertical(id="main"):
                yield TranscriptLog(id="transcript")
                # Above the chatbox: suggestions (when typing '/') and the loader.
                yield CommandSuggestions(self.commands.all(), id="suggestions")
                yield WorkingIndicator(id="working")
                yield Input(
                    placeholder="Message (/ for commands, /img <path> to attach)…",
                    id="prompt",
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

    def action_complete_command(self) -> None:
        """Tab: complete the input to the top suggested command (no-op otherwise)."""
        suggestions = self.query_one(CommandSuggestions)
        top = suggestions.top
        prompt = self.query_one(Input)
        if top and prompt.value.startswith("/"):
            prompt.value = f"/{top} "
            prompt.cursor_position = len(prompt.value)
            suggestions.update_for(prompt.value)

    def on_input_changed(self, event: Input.Changed) -> None:
        """Live-update the slash-command suggestions as the user types."""
        self.query_one(CommandSuggestions).update_for(event.value)

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text or self._busy:
            return
        event.input.value = ""
        self.query_one(CommandSuggestions).update_for("")  # hide on submit

        # Inline command handling using the real registry surface.
        if text.startswith("/"):
            name = text[1:].split(" ", 1)[0].lower()
            if name in ("quit", "exit", "q"):
                self.exit()
                return
            if name == "clear":
                self.query_one(TranscriptLog).clear()
                return
            if name in ("help", "h"):
                self._show_help()
                return
            # Other registered commands are REPL-only in this surface; tell the user
            # rather than sending the slash-line to the model as a question.
            if self.commands.get(name) is not None:
                self.query_one(TranscriptLog).write(
                    f"[dim]/{name} is available in the REPL "
                    f"(python -m app.main --no-tui); not wired in the TUI yet.[/dim]"
                )
                return

        human, _paths = self.runner.make_human(text, attach=None)
        self.query_one(TranscriptLog).add_user(text)
        self._busy = True
        self.query_one(WorkingIndicator).start()
        self.run_worker(self._drive(human), exclusive=True)

    def _show_help(self) -> None:
        log = self.query_one(TranscriptLog)
        log.write("[bold]Commands:[/bold]")
        for cmd in self.commands.all():
            usage = cmd.usage or f"/{cmd.name}"
            log.write(f"  [cyan]{usage:<18}[/cyan] {cmd.help}")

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
            self.query_one(WorkingIndicator).stop()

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
