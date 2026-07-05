"""F28 — user / thread / agent full-screen pickers.

Same visual family as the wizard (centered box, OptionList, Enter picks).
Reused by the launch flow AND the in-chat /user + /threads commands."""
from __future__ import annotations

from datetime import datetime, timezone

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from app.onboarding.flow import BACK

# B2: every picker gets the same Ctrl+B "go back one step" binding, dismissing
# the shared BACK sentinel (a plain str, so it fits the existing `str | None`
# dismiss type with no widening — see app/onboarding/flow.py). priority=True
# mirrors the wizard's ctrl+a fix: no Input/OptionList binding in this Textual
# version (8.2.7) claims ctrl+b, but priority is belt-and-braces should a
# future version add one.
_BACK_BINDING = Binding("ctrl+b", "back", "◀ Back", show=True, priority=True)

_BOX_CSS = """
{cls} {{ align: center middle; }}
#pick-box {{ width: 76; max-width: 96%; height: auto; padding: 1 3;
             border: round $primary; }}
#pick-title {{ text-style: bold; color: $primary; margin-bottom: 1; }}
#pick-hint {{ color: $text-muted; height: 2; }}
{cls} OptionList {{ max-height: 14; margin-bottom: 1; }}
"""


def _age(iso_ts: str) -> str:
    """'3h ago' style relative age from an ISO timestamp ('' on garbage)."""
    try:
        then = datetime.fromisoformat(iso_ts)
        if then.tzinfo is None:  # naive stamp → assume UTC (aware − naive raises)
            then = then.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return ""
    delta = datetime.now(timezone.utc) - then
    secs = int(delta.total_seconds())
    if secs < 90:
        return "just now"
    for unit, span in (("m", 60), ("h", 3600), ("d", 86400)):
        if secs < span * 99:
            return f"{max(1, secs // span)}{unit} ago"
    return f"{secs // 86400}d ago"


class UserPickerScreen(ModalScreen[str | None]):
    """List existing users (MRU first) + a create row; dismisses the user id
    (or ``None`` on Esc/cancel).

    A ``ModalScreen`` (Batch P1): centered overlay, dimmed chat behind — same
    family as ``ApprovalModal``/``McpPanel``."""

    DEFAULT_CSS = _BOX_CSS.format(cls="UserPickerScreen")
    _NEW = "__new__"
    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False), _BACK_BINDING]

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_back(self) -> None:
        self.dismiss(BACK)

    def compose(self) -> ComposeResult:
        from app.onboarding.users import list_users, suggest_user_id

        existing = list_users()
        options = [Option(f"+ New user  ({suggest_user_id()})", id=self._NEW)]
        options += [Option(uid, id=uid) for uid in existing]
        with Vertical(id="pick-box"):
            yield Static("Who is chatting?", id="pick-title")
            yield OptionList(*options, id="user-list", markup=False)
            yield Input(placeholder="new user id (letters, digits, - _)",
                        id="user-new-input")
            yield Static("Enter to choose · type to create", id="pick-hint")

    def on_mount(self) -> None:
        self.query_one("#user-new-input", Input).display = False
        self.query_one("#user-list", OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        from app.onboarding.users import suggest_user_id

        if event.option.id == self._NEW:
            box = self.query_one("#user-new-input", Input)
            box.display = True
            box.value = suggest_user_id()
            box.focus()
        else:
            self.dismiss(str(event.option.id))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        from app.onboarding.users import validate_user_id

        uid = event.value.strip()
        if validate_user_id(uid):
            self.dismiss(uid)
        else:
            self.query_one("#pick-hint", Static).update(
                "Invalid id — 1-64 chars of letters, digits, - and _."
            )


class ThreadPickerScreen(ModalScreen[str | None]):
    """'+ New thread' (default) above resumable threads; dismisses id or None.

    A ``ModalScreen`` (Batch P1): centered overlay, dimmed chat behind."""

    DEFAULT_CSS = _BOX_CSS.format(cls="ThreadPickerScreen")
    _NEW = "__new__"

    BINDINGS = [Binding("escape", "new_thread", "New thread", show=False), _BACK_BINDING]

    def __init__(self, rows: list[tuple[str, dict]], allow_new: bool = True) -> None:
        super().__init__()
        self._rows = rows
        self._allow_new = allow_new

    def action_back(self) -> None:
        self.dismiss(BACK)

    def compose(self) -> ComposeResult:
        options: list[Option] = []
        if self._allow_new:
            options.append(Option("+ New thread", id=self._NEW))
        for tid, e in self._rows:
            title = e.get("title") or tid
            label = f"{title}  ·  {e.get('agent', '?')}  ·  {_age(e.get('last_at', ''))}"
            options.append(Option(label, id=tid))
        with Vertical(id="pick-box"):
            yield Static("Pick a thread", id="pick-title")
            # markup=False: titles are user-authored first-message text — render
            # any Rich-markup-looking brackets literally instead of parsing them.
            yield OptionList(*options, id="thread-list", markup=False)
            hint = "Enter to choose · Esc for new thread" if self._allow_new \
                else "Enter to choose · Esc to cancel"
            yield Static(hint, id="pick-hint")

    def action_new_thread(self) -> None:
        # allow_new=True: Esc picks "+ New thread" (the default highlighted row).
        # allow_new=False (in-chat /threads browser, no such row offered): Esc
        # cancels — both dismiss None, and the consumer already treats None as
        # "nothing to do" either way (see app.py's _picked_thread / _thread_done).
        self.dismiss(None)

    def on_mount(self) -> None:
        self.query_one("#thread-list", OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(None if event.option.id == self._NEW else str(event.option.id))


class AgentPickerScreen(ModalScreen[str | None]):
    """One row per enabled agent (name · model · description); dismisses id,
    ``None`` on Esc/cancel (both consumers already treat a falsy result as
    "keep the current agent"), or the B2 BACK sentinel on Ctrl+B.

    A ``ModalScreen`` (Batch P1): centered overlay, dimmed chat behind."""

    DEFAULT_CSS = _BOX_CSS.format(cls="AgentPickerScreen")
    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False), _BACK_BINDING]

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_back(self) -> None:
        self.dismiss(BACK)

    def compose(self) -> ComposeResult:
        from app.core.agent_profiles import list_agent_profiles

        options = []
        for p in list_agent_profiles():
            model = p.model or "env default"
            options.append(Option(f"{p.name}  ·  {model}\n  {p.description}",
                                  id=p.agent_id))
        with Vertical(id="pick-box"):
            yield Static("Pick an agent", id="pick-title")
            # markup=False: names/descriptions come from meta.yaml — plain text.
            yield OptionList(*options, id="agent-list", markup=False)
            yield Static("Enter to choose", id="pick-hint")

    def on_mount(self) -> None:
        self.query_one("#agent-list", OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(str(event.option.id))
