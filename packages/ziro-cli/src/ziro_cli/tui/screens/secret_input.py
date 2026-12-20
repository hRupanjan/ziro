"""F57 item 6: a password-masked input for ``/secrets set NAME``. The value goes straight to the
store from the caller's callback; it is never echoed, logged or put in the transcript."""
from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Label


class SecretInputScreen(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    SecretInputScreen { align: center middle; }
    SecretInputScreen > Vertical { width: 70; height: auto; padding: 1 2; border: round $accent; background: $surface; }
    """

    def __init__(self, name: str) -> None:
        super().__init__()
        self.secret_name = name

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(f"Value for {self.secret_name} (hidden). Enter saves, Esc cancels.", markup=False)
            yield Input(password=True, id="secret-value")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip() or None)

    def action_cancel(self) -> None:
        self.dismiss(None)
