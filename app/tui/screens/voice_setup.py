"""B4 — a full-screen prompt when ``/voice`` can't turn voice on: the agent's
voice_policy.yaml is disabled, the ``voice-local`` deps are missing, or the
Piper voice model hasn't been downloaded. Same visual family as the wizard and
pickers (centered ``#pick-box``); offers the F21 capability plane's guided
install right here instead of a dead-end error message."""
from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static


class VoiceSetupScreen(ModalScreen[bool]):
    """Dismisses ``True`` ("Download & enable") or ``False`` ("Not now" / Esc).

    A ``ModalScreen`` (Batch P1): centered overlay, dimmed chat behind — same
    family as ``ApprovalModal``/``McpPanel``."""

    DEFAULT_CSS = """
    VoiceSetupScreen { align: center middle; }
    #pick-box { width: 76; max-width: 96%; height: auto; padding: 1 3;
                border: round $primary; }
    #pick-title { text-style: bold; color: $primary; margin-bottom: 1; }
    #voice-missing { margin-bottom: 1; }
    #voice-missing Static { color: $text-muted; }
    #voice-setup-buttons { height: auto; margin-top: 1; }
    #voice-setup-buttons Button { margin-right: 2; }
    """

    BINDINGS = [Binding("escape", "not_now", "Not now", show=False)]

    def __init__(self, missing: list[str]) -> None:
        super().__init__()
        self._missing = list(missing)

    def compose(self) -> ComposeResult:
        from textual.containers import Horizontal

        with Vertical(id="pick-box"):
            yield Static("Voice needs setup", id="pick-title")
            with Vertical(id="voice-missing"):
                for line in self._missing:
                    # markup=False: a folded-in exception message or capability
                    # probe string may contain literal '[' ']' — render verbatim
                    # rather than parsing it as Rich markup (same rationale as
                    # ThreadPickerScreen's user-authored titles).
                    yield Static(f"- {line}", markup=False)
            with Horizontal(id="voice-setup-buttons"):
                yield Button("Download & enable", id="voice-setup-yes", variant="primary")
                yield Button("Not now", id="voice-setup-no")

    def on_mount(self) -> None:
        self.query_one("#voice-setup-yes", Button).focus()

    def action_not_now(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "voice-setup-yes")
