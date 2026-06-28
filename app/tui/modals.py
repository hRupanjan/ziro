"""The HITL approval modal for the DeepAgent TUI (F12).

:class:`ApprovalModal` renders the *same* :class:`InterruptRequest` the console
prompt renders (``render_interactive`` in ``app/graph/interrupts.py``), but as a
:class:`textual.screen.ModalScreen` that dismisses with an
:class:`InterruptResponse`, fully reusing the F02 interrupt contract.

- ``TOOL_PERMISSION`` / ``VALIDATION`` → one :class:`Button` per option (or a
  single default button when no options are declared). A press dismisses with
  ``InterruptResponse(action=<opt>, source="human")``.
- ``HANDOFF`` → an :class:`Input` whose submitted text becomes the free-text
  reply (``InterruptResponse(action=<text>, source="human")``).
"""

from __future__ import annotations

from typing import Literal

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static

from app.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse

ButtonVariant = Literal["default", "primary", "success", "warning", "error"]

# Colour the choice by what it does: green-ish accent for "go ahead", error red for
# "stop", neutral for anything custom — so the safe/affirmative action reads at a glance.
_AFFIRMATIVE = {"allow", "approve", "accept", "yes", "continue", "proceed"}
_DESTRUCTIVE = {"deny", "reject", "no", "cancel", "stop", "block"}


class ApprovalModal(ModalScreen[InterruptResponse]):
    """Render an :class:`InterruptRequest`; dismiss with an :class:`InterruptResponse`.

    This is a *decision* dialog, not a menu: it must return a response, so there is no
    bare close — the option buttons (or the handoff reply) ARE the way out."""

    def __init__(self, req: InterruptRequest) -> None:
        super().__init__()
        self.req = req

    def compose(self) -> ComposeResult:
        with Vertical(id="modal"):
            yield Static(
                f"⏸  {self.req.kind.value} — action required",
                id="title", classes="modal-title",
            )
            yield Static(self.req.reason, id="reason")
            if self.req.payload:
                yield Static(str(self.req.payload), id="detail")

            if self.req.kind == InterruptKind.HANDOFF:
                yield Input(placeholder="Type your reply…", id="handoff-reply")
                yield Static("Type a reply, then Enter or Send.", classes="modal-hint")
                with Horizontal(classes="modal-actions"):
                    yield Button("Send", id="handoff-send", variant="primary")
            else:
                options = self.req.options or [self.req.default_action or "deny"]
                yield Static("Choose an option to continue.", classes="modal-hint")
                with Horizontal(classes="modal-actions"):
                    for opt in options:
                        low = opt.lower()
                        variant: ButtonVariant = (
                            "primary" if low in _AFFIRMATIVE
                            else "error" if low in _DESTRUCTIVE
                            else "default"
                        )
                        yield Button(opt, id=f"opt-{opt}", variant=variant)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if (event.button.id or "") == "handoff-send":
            reply = self.query_one("#handoff-reply", Input).value
            self.dismiss(InterruptResponse(action=reply, source="human"))
            return
        action = (event.button.id or "").removeprefix("opt-")
        self.dismiss(InterruptResponse(action=action, source="human"))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(InterruptResponse(action=event.value, source="human"))
