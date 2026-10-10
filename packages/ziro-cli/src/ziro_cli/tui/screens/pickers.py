"""F28 — user / thread / agent full-screen pickers.

Same visual family as the wizard (centered box, OptionList, Enter picks).
Reused by the launch flow AND the in-chat /user + /threads commands."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Awaitable, Callable

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ziro_cli.onboarding.flow import BACK, NEW

# B2: every picker gets the same Ctrl+B "go back one step" binding, dismissing
# the shared BACK sentinel (a plain str, so it fits the existing `str | None`
# dismiss type with no widening — see ziro_cli/onboarding/flow.py). priority=True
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
        from ziro.state.users import list_users, suggest_user_id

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
        from ziro.state.users import suggest_user_id

        if event.option.id == self._NEW:
            box = self.query_one("#user-new-input", Input)
            box.display = True
            box.value = suggest_user_id()
            box.focus()
        else:
            self.dismiss(str(event.option.id))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        from ziro.state.users import validate_user_id

        uid = event.value.strip()
        if validate_user_id(uid):
            self.dismiss(uid)
        else:
            self.query_one("#pick-hint", Static).update(
                "Invalid id: 1-64 chars of letters, digits, - and _."
            )


class ThreadPickerScreen(ModalScreen[str | None]):
    """'+ New thread' (default) above resumable threads; dismisses one of:

    - a thread id   — resume that thread
    - ``NEW``       — start a fresh thread
    - ``BACK``      — Ctrl+B, step back (launch flow only)
    - ``None``      — Esc/cancel, do nothing

    ``allow_new`` renders the "+ New thread" row. ``esc_starts_new`` (default:
    ``None``, meaning "same as ``allow_new``") says what Esc means, and is
    SEPARATE from ``allow_new`` on purpose: at launch there is no current
    thread, so Esc → new is correct; in-chat, Esc must keep the thread you are
    in. One flag cannot honestly express both, and conflating them is why the
    row could not simply be enabled in-chat (the row and Esc both dismissed
    ``None``, so the consumer could not tell "start fresh" from "cancel").
    Defaulting ``esc_starts_new`` to ``allow_new`` keeps "Esc does what the row
    does" true unless a caller explicitly overrides it — the in-chat picker
    passes ``allow_new=True, esc_starts_new=False`` to offer the row while
    keeping Esc as "stay on the current thread".

    An optional ``on_delete`` (thread deletion, Batch 2) wires a destructive Del
    key on a highlighted REAL thread row: confirm via ``ConfirmModal``, then
    run the async callback and — on success — drop that row from the
    ``OptionList`` in place, staying open (delete several, then pick one)."""

    DEFAULT_CSS = _BOX_CSS.format(cls="ThreadPickerScreen")
    # The "+ New thread" row's Option id IS the NEW sentinel — deliberately the
    # SAME object as ziro_cli.onboarding.flow.NEW, not a same-valued lookalike. Two
    # independently-declared "__new__" strings would make on_option_list_option_selected's
    # special case correct only by string-coincidence, and no test could tell
    # that apart from a mutant that drops the special case entirely (dismissing
    # `str(event.option.id)` unconditionally also yields "__new__" for this row).
    _NEW = NEW

    BINDINGS = [
        Binding("escape", "escape", "Cancel / new thread", show=False),
        _BACK_BINDING,
        Binding("delete", "delete_thread", "Delete", show=True),
    ]

    def __init__(
        self,
        rows: list[tuple[str, dict]],
        allow_new: bool = True,
        esc_starts_new: bool | None = None,
        on_delete: "Callable[[str], Awaitable[bool]] | None" = None,
    ) -> None:
        super().__init__()
        self._rows = rows
        self._allow_new = allow_new
        # Default: Esc does what the row does. allow_new=False + esc_starts_new=True
        # is an incoherent state — Esc would return NEW, the sentinel for a row that
        # was never offered — and it regresses the documented allow_new=False Esc-cancels
        # fix (tests/test_onboarding_screens.py::test_thread_picker_esc_cancels_when_new_not_allowed).
        # An explicit False is what the in-chat picker passes: it DOES offer the row,
        # but Esc there must keep the thread you are in.
        self._esc_starts_new = allow_new if esc_starts_new is None else esc_starts_new
        self._on_delete = on_delete
        self._titles = {tid: (e.get("title") or tid) for tid, e in rows}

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
            hint_bits = ["Enter to choose"]
            # Keyed on esc_starts_new, NOT allow_new: with the row shown in-chat
            # (allow_new=True, esc_starts_new=False) the old wording would claim
            # "Esc for new thread" while Esc actually cancels.
            hint_bits.append(
                "Esc for new thread" if self._esc_starts_new else "Esc to cancel"
            )
            if self._on_delete is not None:
                hint_bits.append("Del to delete")
            yield Static("  ·  ".join(hint_bits), id="pick-hint")

    def action_escape(self) -> None:
        """Esc: start fresh (launch — nothing to cancel to) or cancel (in-chat)."""
        self.dismiss(NEW if self._esc_starts_new else None)

    def on_mount(self) -> None:
        self.query_one("#thread-list", OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(NEW if event.option.id == self._NEW else str(event.option.id))

    def action_delete_thread(self) -> None:
        """Del on a highlighted REAL thread row -> confirm -> on confirm, run
        ``on_delete`` and drop the row in place. A no-op when ``on_delete``
        isn't wired, nothing is highlighted, or the highlighted row IS the
        "+ New thread" sentinel."""
        if self._on_delete is None:
            return
        ol = self.query_one("#thread-list", OptionList)
        idx = ol.highlighted
        if idx is None:
            return
        option = ol.get_option_at_index(idx)
        tid = option.id
        if tid is None or tid == self._NEW:
            return
        title = self._titles.get(tid, tid)

        from ziro_cli.tui.screens.info_modals import ConfirmModal

        def _after_confirm(ok: bool | None) -> None:
            if ok:
                self.run_worker(self._do_delete(tid), exclusive=False)

        self.app.push_screen(
            ConfirmModal(f"Delete '{title}' and its conversation? This can't be undone."),
            _after_confirm,
        )

    async def _do_delete(self, tid: str) -> None:
        assert self._on_delete is not None
        ok = await self._on_delete(tid)
        if ok:
            self.query_one("#thread-list", OptionList).remove_option(tid)
            self._titles.pop(tid, None)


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
        # flavour-core invariant: scope the list to the active flavour's members
        # (an out-of-flavour agent is never selectable). flavour_runtime is
        # config-free, so this keeps the screen torch/config-free.
        from ziro.core.agent_profiles import list_agent_profiles
        from ziro.core.flavour_runtime import active_flavour

        man = active_flavour()
        name = man.name if man is not None else None
        options = []
        for p in list_agent_profiles(flavour=name):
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


class FlavourPickerScreen(ModalScreen[str | None]):
    """One row per flavour (name · description); dismisses the flavour name,
    ``None`` on Esc/cancel, or the B2 BACK sentinel on Ctrl+B. Same visual
    family as ``AgentPickerScreen`` (copied verbatim, swapped source/labels).

    A ``ModalScreen`` (Batch P1): centered overlay, dimmed chat behind."""

    DEFAULT_CSS = _BOX_CSS.format(cls="FlavourPickerScreen")
    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False), _BACK_BINDING]

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_back(self) -> None:
        self.dismiss(BACK)

    def compose(self) -> ComposeResult:
        from ziro.core.agent_profiles import all_flavours

        options = []
        for m in all_flavours():
            options.append(Option(f"{m.name}  ·  {m.description}", id=m.name))
        with Vertical(id="pick-box"):
            yield Static("Pick a flavour", id="pick-title")
            # markup=False: names/descriptions come from flavours/<name>/flavour.yaml — plain text.
            yield OptionList(*options, id="flavour-list", markup=False)
            yield Static("Enter to choose", id="pick-hint")

    def on_mount(self) -> None:
        self.query_one("#flavour-list", OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(str(event.option.id))
