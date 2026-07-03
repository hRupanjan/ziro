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

:class:`QuestionModal` renders an ``ASK_USER_QUESTION`` :class:`InterruptRequest`
(LLM-initiated clarifying questions, F-ask-user-question) as one
:class:`RadioSet`/:class:`Checkbox` group per question, dismissing with
``InterruptResponse(action="answered", payload={"answers": {...}})`` — the same
contract the REPL's ``render_interactive`` produces, so ``app/clarify/tools.py``
consumes both identically.
"""

from __future__ import annotations

import re
from typing import Literal

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, RadioButton, RadioSet, Static

from app.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse

ButtonVariant = Literal["default", "primary", "success", "warning", "error"]

# Colour the choice by what it does: green-ish accent for "go ahead", error red for
# "stop", neutral for anything custom — so the safe/affirmative action reads at a glance.
_AFFIRMATIVE = {"allow", "approve", "accept", "yes", "continue", "proceed"}
_DESTRUCTIVE = {"deny", "reject", "no", "cancel", "stop", "block"}


class ApprovalModal(ModalScreen[InterruptResponse]):
    """Render an :class:`InterruptRequest`; dismiss with an :class:`InterruptResponse`.

    This is a *decision* dialog, not a menu: it must return a response, so there is no
    bare close — the option buttons (or the handoff reply) ARE the way out.

    Fully keyboard-operable so it works even when the terminal doesn't forward mouse:
    Left/Right (or Up/Down) move between the option buttons, Enter confirms the focused
    one, and Esc denies (the safe default). This is what lets the user reach ``deny`` /
    ``allow_always`` without clicking — the focused button alone is otherwise the only
    reachable choice.
    """

    BINDINGS = [
        Binding("escape", "cancel", "Deny", show=False),
        # Arrow keys move between option buttons (gated off for the handoff input,
        # where arrows must move the text cursor — see check_action).
        Binding("left", "modal_focus(-1)", show=False),
        Binding("up", "modal_focus(-1)", show=False),
        Binding("right", "modal_focus(1)", show=False),
        Binding("down", "modal_focus(1)", show=False),
    ]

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
                yield Static(
                    "Type a reply, then Enter or Send · Esc cancels", classes="modal-hint"
                )
                with Horizontal(classes="modal-actions"):
                    yield Button("Send", id="handoff-send", variant="primary")
            else:
                options = self.req.options or [self.req.default_action or "deny"]
                yield Static(
                    "←→ choose · Enter confirm · Esc deny", classes="modal-hint"
                )
                with Horizontal(classes="modal-actions"):
                    for opt in options:
                        low = opt.lower()
                        variant: ButtonVariant = (
                            "primary" if low in _AFFIRMATIVE
                            else "error" if low in _DESTRUCTIVE
                            else "default"
                        )
                        yield Button(opt, id=f"opt-{opt}", variant=variant)

    def on_mount(self) -> None:
        # Focus the first option button so the arrow/Enter keys work immediately
        # (the handoff modal auto-focuses its Input, which is what we want there).
        if self.req.kind != InterruptKind.HANDOFF:
            buttons = self.query(Button)
            if buttons:
                buttons.first().focus()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        # In the handoff modal the Input owns the arrows (text cursor); only the
        # button modals navigate with arrows. Esc/Enter always work.
        if action == "modal_focus" and self.req.kind == InterruptKind.HANDOFF:
            return False
        return True

    def action_modal_focus(self, delta: int) -> None:
        """Left/Up → previous button, Right/Down → next button."""
        if delta < 0:
            self.focus_previous()
        else:
            self.focus_next()

    def action_cancel(self) -> None:
        """Esc → the safe way out: an explicit ``deny`` option, else the request's
        declared default action (which is fail-closed for permission prompts)."""
        opts = {o.lower(): o for o in (self.req.options or [])}
        safe = opts.get("deny") or self.req.default_action or "deny"
        self.dismiss(InterruptResponse(action=safe, source="human"))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if (event.button.id or "") == "handoff-send":
            reply = self.query_one("#handoff-reply", Input).value
            self.dismiss(InterruptResponse(action=reply, source="human"))
            return
        action = (event.button.id or "").removeprefix("opt-")
        self.dismiss(InterruptResponse(action=action, source="human"))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(InterruptResponse(action=event.value, source="human"))


_LABEL_COLUMN = 28  # padding width so descriptions line up into a quiet second column


def _option_label(opt: dict) -> str:
    """An option's on-screen label: the choice, plus its description (if any)
    rendered as a trailing dim aside on the same line — a description is
    context for the choice, not a second list item. Labels are padded to a
    shared column so descriptions line up down the list instead of staggering
    with each label's length (ljust is a no-op past the column width, so a
    long label just loses the alignment for its own row, not the others)."""
    desc = (opt.get("description") or "").strip()
    if not desc:
        return opt["label"]
    return f"{opt['label'].ljust(_LABEL_COLUMN)}[dim]{desc}[/dim]"


def _slug(text: str) -> str:
    """Turn arbitrary question/option text into a valid Textual widget id
    (``[a-zA-Z_][a-zA-Z0-9_-]*``) — headers/labels are free text (e.g. "Auth
    method") and Textual's id grammar rejects spaces, so widget ids are built
    from this slug while the original text stays the dict key in ``answers``."""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", text).strip("_") or "q"
    if slug[0].isdigit():
        slug = f"q_{slug}"
    return slug


class QuestionModal(ModalScreen[InterruptResponse]):
    """Render an ``ASK_USER_QUESTION`` :class:`InterruptRequest` as N questions,
    each a :class:`RadioSet` (single-select) or a set of :class:`Checkbox`es
    (multi-select), plus a free-text "Other" input. Dismisses with
    ``InterruptResponse(action="answered", payload={"answers": {...}})`` — the
    same contract ``render_interactive``'s ``_render_ask_user_question`` produces
    for the REPL, so ``app/clarify/tools.py`` handles both identically.

    Esc answers every question with its first (recommended) option rather than
    blocking — mirrors the tool's own headless best-effort fallback.
    """

    BINDINGS = [
        Binding("escape", "cancel", "Use defaults", show=False),
    ]

    def __init__(self, req: InterruptRequest) -> None:
        super().__init__()
        self.req = req
        self.questions: list[dict] = list(req.payload.get("questions", []))

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="modal", classes="question-modal"):
            yield Static("⏸  Clarifying question(s)", id="title", classes="modal-title")
            for q in self.questions:
                header_slug = _slug(q["header"])
                with Vertical(classes="question-block"):
                    yield Static(q["header"].upper(), classes="question-chip")
                    yield Static(q["question"], classes="question-text")
                    if q.get("multi_select"):
                        for opt in q["options"]:
                            yield Checkbox(
                                _option_label(opt),
                                id=f"q-{header_slug}-opt-{_slug(opt['label'])}",
                            )
                    else:
                        with RadioSet(id=f"radioset-{header_slug}"):
                            for opt in q["options"]:
                                yield RadioButton(
                                    _option_label(opt),
                                    id=f"q-{header_slug}-opt-{_slug(opt['label'])}",
                                )
                    yield Input(
                        placeholder="Other (free text)…",
                        id=f"other-{header_slug}",
                        classes="other-input",
                    )
            yield Static("Enter/click Submit · Esc uses recommended defaults", classes="modal-hint")
            with Horizontal(classes="modal-actions"):
                yield Button("Submit", id="question-submit", variant="primary")

    def on_mount(self) -> None:
        radio_sets = self.query(RadioSet)
        if radio_sets:
            radio_sets.first().focus()

    def _collect_answers(self) -> dict[str, list[str] | str]:
        answers: dict[str, list[str] | str] = {}
        for q in self.questions:
            header = q["header"]
            header_slug = _slug(header)
            other = self.query_one(f"#other-{header_slug}", Input).value.strip()
            if other:
                answers[header] = f"Other: {other}"
                continue
            if q.get("multi_select"):
                selected = [
                    opt["label"]
                    for opt in q["options"]
                    if self.query_one(f"#q-{header_slug}-opt-{_slug(opt['label'])}", Checkbox).value
                ]
                answers[header] = selected or [q["options"][0]["label"]]
            else:
                radio_set = self.query_one(f"#radioset-{header_slug}", RadioSet)
                pressed = radio_set.pressed_button
                label = pressed.label.plain if pressed is not None else q["options"][0]["label"]
                answers[header] = [label]
        return answers

    def action_cancel(self) -> None:
        answers = {q["header"]: [q["options"][0]["label"]] for q in self.questions}
        self.dismiss(InterruptResponse(action="answered", payload={"answers": answers}, source="human"))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if (event.button.id or "") == "question-submit":
            self.dismiss(
                InterruptResponse(action="answered", payload={"answers": self._collect_answers()}, source="human")
            )
