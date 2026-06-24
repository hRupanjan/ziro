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

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static

from app.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse


class ApprovalModal(ModalScreen[InterruptResponse]):
    """Render an :class:`InterruptRequest`; dismiss with an :class:`InterruptResponse`."""

    def __init__(self, req: InterruptRequest) -> None:
        super().__init__()
        self.req = req

    def compose(self) -> ComposeResult:
        with Vertical(id="modal"):
            yield Static(
                f"⏸  {self.req.kind.value} — action required", id="title"
            )
            yield Static(self.req.reason, id="reason")
            if self.req.payload:
                yield Static(str(self.req.payload), id="detail")

            if self.req.kind == InterruptKind.HANDOFF:
                yield Input(placeholder="Type your reply…", id="handoff-reply")
            else:
                options = self.req.options or [self.req.default_action or "deny"]
                for opt in options:
                    yield Button(opt, id=f"opt-{opt}")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        action = button_id.removeprefix("opt-")
        self.dismiss(InterruptResponse(action=action, source="human"))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(InterruptResponse(action=event.value, source="human"))
