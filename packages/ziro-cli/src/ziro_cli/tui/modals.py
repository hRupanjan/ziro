"""The HITL approval modal for the Ziro TUI (F12).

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

:class:`PlanApprovalModal` renders a ``PLAN_APPROVAL`` :class:`InterruptRequest`
(the modes plan gate's ``exit_plan_mode`` tool): the plan as scrollable Markdown
plus Approve/Reject buttons, dismissing with
``InterruptResponse(action="approve"|"reject", source="human")``.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Literal

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
# escape_markup escapes EVERY '[' — textual/rich escape leave a lone/unclosed '[' that
# Textual's visualize parser then crashes on (see ziro_cli.tui.widgets.escape_markup).
from ziro_cli.tui.theme import ThemedMarkdown
from ziro_cli.tui.widgets import escape_markup as markup_escape
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, RadioButton, Static

from ziro.graph.approvals import ApprovalQueue, Pending
from ziro.graph.interrupts import InterruptKind, InterruptRequest, InterruptResponse, prompt_details, prompt_reason, script_code

ButtonVariant = Literal["default", "primary", "success", "warning", "error"]

# Colour the choice by what it does: green-ish accent for "go ahead", error red for
# "stop", neutral for anything custom — so the safe/affirmative action reads at a glance.
_AFFIRMATIVE = {"allow", "allow_session", "approve", "accept", "yes", "continue", "proceed"}
_DESTRUCTIVE = {"deny", "reject", "no", "cancel", "stop", "block"}

UNSOLICITED_GUARD_SECONDS = 0.5
"""A modal that opened on its own ignores Enter for this long, so a keystroke meant for the input cannot answer it."""


class QueueModal(ModalScreen[InterruptResponse]):
    """A modal that shows one queued :class:`Pending` and answers it through the queue.

    The app's modal worker is the only place one opens. ``unsolicited`` is True unless it opened
    in direct reply to a key the user pressed; such a modal ignores Enter until
    ``clock() - opened_at >= UNSOLICITED_GUARD_SECONDS`` (``clock`` is injectable for tests).
    ``count`` is the live queue length, shown as "1 of N" when above one.
    """

    BINDINGS = [Binding("enter", "guard_enter", show=False, priority=True)]

    def __init__(
        self,
        pending: Pending,
        queue: ApprovalQueue,
        *,
        unsolicited: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__()
        self.pending = pending
        self.queue = queue
        self.req = pending.req
        self.unsolicited = unsolicited
        self._clock = clock
        self._opened_at = clock()

    def _guarded(self) -> bool:
        return self.unsolicited and self._clock() - self._opened_at < UNSOLICITED_GUARD_SECONDS

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        # The priority Enter binding only exists to swallow the key: off once the guard has passed.
        if action == "guard_enter":
            return self._guarded()
        return True

    def action_guard_enter(self) -> None:
        """Swallow an early Enter."""

    def counter(self) -> Static:
        return Static("", id="queue-count", classes="modal-hint")

    def set_count(self, count: int) -> None:
        for widget in self.query("#queue-count").results(Static):  # none until composed: on_mount sets it
            widget.display = count > 1
            widget.update(f"1 of {count}")

    def on_mount(self) -> None:
        self.set_count(len(self.queue))

    def finish(self, resp: InterruptResponse) -> None:
        """Answer the item (a no-op when it is gone) and close."""
        self.queue.answer(self.pending.seq, resp)
        self.dismiss(resp)

    def close_unanswered(self) -> None:
        """The item left the queue (cancelled): close without answering."""
        self.dismiss(InterruptResponse(action="deny", source="auto_deny"))


class ApprovalModal(QueueModal):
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

    def compose(self) -> ComposeResult:
        with Vertical(id="modal"):
            yield Static(
                f"⏸  {self.req.kind.value}: action required",
                id="title", classes="modal-title",
            )
            yield self.counter()
            chip = self.req.payload.get("chip") if isinstance(self.req.payload, dict) else None
            if chip:
                yield Static(markup_escape(str(chip).upper()), id="chip", classes="approval-chip")
            yield Static(markup_escape(prompt_reason(self.req)), id="reason")
            code = script_code(self.req)
            if detail := prompt_details(self.req):
                yield Static(markup_escape(str(detail)), id="detail", classes="beside-code" if code else None)
            if code:  # scrolls by itself, so the buttons stay on the screen however long it is
                with VerticalScroll(id="script-code"):
                    yield Static(markup_escape(code))
                yield Static("↑ from allow: into the code, ↑↓ PgUp PgDn scroll · Tab: back", classes="modal-hint")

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
                        label = "Allow for session" if low == "allow_session" else opt
                        yield Button(label, id=f"opt-{opt}", variant=variant)
                if "allow_session" in self.req.options:
                    yield Static(
                        "Allow every call of this tool for this session, all agents. "
                        "Lasts until this thread is deleted.",
                        classes="modal-hint",
                    )

    def on_mount(self) -> None:
        # Focus the first option button so the arrow/Enter keys work immediately
        # (the handoff modal auto-focuses its Input, which is what we want there).
        # A modal that opened on its own focuses "deny" instead.
        if self.req.kind != InterruptKind.HANDOFF:
            buttons = self.query(Button)
            deny = self.query("#opt-deny") if self.unsolicited else ()
            if deny:
                deny.first().focus()
            elif buttons:
                buttons.first().focus()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        # In the handoff modal the Input owns the arrows (text cursor); only the
        # button modals navigate with arrows. Esc/Enter always work.
        if action == "modal_focus" and self.req.kind == InterruptKind.HANDOFF:
            return False
        return super().check_action(action, parameters)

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
        self.finish(InterruptResponse(action=safe, source="human"))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if (event.button.id or "") == "handoff-send":
            reply = self.query_one("#handoff-reply", Input).value
            self.finish(InterruptResponse(action=reply, source="human"))
            return
        action = (event.button.id or "").removeprefix("opt-")
        self.finish(InterruptResponse(action=action, source="human"))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.finish(InterruptResponse(action=event.value, source="human"))


_MD_CODE = re.compile(r"`([^`]+)`")
_MD_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_MD_ITALIC = re.compile(r"\*([^*]+)\*")


def _render_description_markdown(desc: str) -> str:
    """Lightweight inline Markdown for option descriptions — `code`, **bold**,
    and *italic* — converted to Textual markup tags.

    ``_italic_`` (underscore-delimited) is deliberately NOT supported: this
    codebase's own descriptions are full of identifiers like ``search_tools``
    / ``web_fetch``, and a naive underscore-emphasis regex has no notion of
    "intraword" the way CommonMark does — it would misread half of every
    snake_case name as italics. Asterisks don't collide with that.

    The raw text is escaped FIRST (``textual.markup.escape``), so any literal
    ``[...]`` in LLM-authored description text can never be read back as a
    markup tag; every substitution below only ever adds tags this function
    controls, never raw input, so escaping happens exactly once.
    """
    text = markup_escape(desc)
    text = _MD_CODE.sub(lambda m: f"[reverse] {m.group(1)} [/reverse]", text)
    text = _MD_BOLD.sub(lambda m: f"[b]{m.group(1)}[/b]", text)
    text = _MD_ITALIC.sub(lambda m: f"[i]{m.group(1)}[/i]", text)
    return text


def _option_label(opt: dict) -> str:
    """An option's own line: just the escaped label. The description (if any)
    renders as a separate, independently-wrapped ``Static`` line below it
    (see ``QuestionModal.compose``) — a single toggle-button line can't wrap
    or grow the way free text needs to, so cramming both onto one line either
    glues them together (long label) or truncates the description outright
    at the modal's edge (reported against a live TUI run: readable neither
    way)."""
    return markup_escape(opt["label"])


def _slug(text: str) -> str:
    """Turn arbitrary question/option text into a valid Textual widget id
    (``[a-zA-Z_][a-zA-Z0-9_-]*``) — headers/labels are free text (e.g. "Auth
    method") and Textual's id grammar rejects spaces, so widget ids are built
    from this slug while the original text stays the dict key in ``answers``."""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", text).strip("_") or "q"
    if slug[0].isdigit():
        slug = f"q_{slug}"
    return slug


class QuestionModal(QueueModal):
    """Render an ``ASK_USER_QUESTION`` :class:`InterruptRequest` as N questions,
    each option as its own toggle (:class:`RadioButton` for single-select,
    :class:`Checkbox` for multi-select) with its description — if any — as a
    separate, independently word-wrapped line below it, plus a free-text
    "Other" input. Dismisses with ``InterruptResponse(action="answered",
    payload={"answers": {...}})`` — the same contract ``render_interactive``'s
    ``_render_ask_user_question`` produces for the REPL, so
    ``app/clarify/tools.py`` handles both identically.

    Single-select exclusivity is enforced by hand (``on_radio_button_changed``)
    rather than via :class:`RadioSet`: ``RadioSet`` only supports plain
    ``RadioButton`` children (its selection/keyboard-nav logic indexes its
    child list expecting every entry to be one), so a description line
    injected between options would corrupt that indexing. Each single-select
    question's ``RadioButton``s instead share a ``rg-<slug>`` class as their
    group marker.

    Esc answers every question with its first (recommended) option rather than
    blocking — mirrors the tool's own headless best-effort fallback.
    """

    BINDINGS = [
        Binding("escape", "cancel", "Use defaults", show=False),
    ]

    @property
    def questions(self) -> list[dict]:
        return list(self.req.payload.get("questions", []))

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="modal", classes="question-modal"):
            yield Static("⏸  Clarifying question(s)", id="title", classes="modal-title")
            yield self.counter()
            for q in self.questions:
                header_slug = _slug(q["header"])
                with Vertical(classes="question-block"):
                    yield Static(markup_escape(q["header"].upper()), classes="question-chip")
                    yield Static(markup_escape(q["question"]), classes="question-text")
                    for opt in q["options"]:
                        opt_id = f"q-{header_slug}-opt-{_slug(opt['label'])}"
                        with Vertical(classes="option-row"):
                            if q.get("multi_select"):
                                yield Checkbox(_option_label(opt), id=opt_id, classes="option-toggle")
                            else:
                                yield RadioButton(
                                    _option_label(opt),
                                    id=opt_id,
                                    classes=f"option-toggle rg-{header_slug}",
                                )
                            desc = (opt.get("description") or "").strip()
                            if desc:
                                yield Static(_render_description_markdown(desc), classes="option-desc")
                    yield Input(
                        placeholder="Other (free text)…",
                        id=f"other-{header_slug}",
                        classes="other-input",
                    )
            yield Static("Enter/click Submit · Esc uses recommended defaults", classes="modal-hint")
            with Horizontal(classes="modal-actions"):
                yield Button("Submit", id="question-submit", variant="primary")

    def on_mount(self) -> None:
        toggles = self.query("RadioButton, Checkbox")
        if toggles:
            toggles.first().focus()

    def on_radio_button_changed(self, event: RadioButton.Changed) -> None:
        """Enforce single-select exclusivity by hand (no RadioSet — see the
        class docstring): turning one RadioButton on turns every other
        RadioButton sharing its ``rg-<slug>`` group class off."""
        event.stop()
        if not event.radio_button.value:
            return
        group = next((c for c in event.radio_button.classes if c.startswith("rg-")), None)
        if group is None:
            return
        for rb in self.query(RadioButton):
            if rb is not event.radio_button and group in rb.classes:
                rb.value = False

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
                checked = [
                    opt["label"]
                    for opt in q["options"]
                    if self.query_one(f"#q-{header_slug}-opt-{_slug(opt['label'])}", RadioButton).value
                ]
                answers[header] = [checked[0]] if checked else [q["options"][0]["label"]]
        return answers

    def action_cancel(self) -> None:
        answers = {q["header"]: [q["options"][0]["label"]] for q in self.questions}
        self.finish(InterruptResponse(action="answered", payload={"answers": answers}, source="human"))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if (event.button.id or "") == "question-submit":
            self.finish(
                InterruptResponse(action="answered", payload={"answers": self._collect_answers()}, source="human")
            )


class PlanApprovalModal(QueueModal):
    """Render a ``PLAN_APPROVAL`` :class:`InterruptRequest` (the modes plan
    gate's ``exit_plan_mode`` tool, ``ziro/modes/tools.py``): the proposed
    plan rendered as Markdown in a scrollable body, plus Approve/Reject
    buttons. Dismisses with ``InterruptResponse(action="approve"|"reject",
    source="human")`` — the same contract the REPL's ``_render_plan_approval``
    produces, so ``ziro/modes/tools.py`` handles both identically.

    Esc rejects (the safe default, mirroring ``ApprovalModal.action_cancel``'s
    deny-first-if-present rule — ``reject`` here is always the declared
    "stop" option)."""

    BINDINGS = [
        Binding("escape", "cancel", "Reject", show=False),
    ]

    @property
    def plan(self) -> str:
        return str(self.req.payload.get("plan", ""))

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="modal", classes="plan-modal"):
            yield Static("⏸  Review plan", id="title", classes="modal-title")
            yield self.counter()
            yield Static(ThemedMarkdown(self.plan), id="plan-body")
            yield Static("Tab choose · Enter confirm · Esc reject", classes="modal-hint")
            with Horizontal(classes="modal-actions"):
                yield Button("Reject", id="opt-reject", variant="error")
                yield Button("Approve", id="opt-approve", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#opt-reject" if self.unsolicited else "#opt-approve", Button).focus()

    def action_cancel(self) -> None:
        self.finish(InterruptResponse(action="reject", source="human"))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        action = (event.button.id or "").removeprefix("opt-")
        self.finish(InterruptResponse(action=action, source="human"))


class ResumeTurnModal(QueueModal):
    """Ask whether to continue a thread left unfinished by a crashed process."""

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="modal"):
            yield Static("⏸  Continue unfinished turn?", id="title", classes="modal-title")
            yield self.counter()
            yield Static(markup_escape(self.req.reason), id="reason")
            for call in self.req.payload.get("finished_calls", []):
                yield Static(markup_escape(str(call)), classes="resume-call")
            for call in self.req.payload.get("pending_calls", []):
                yield Static(markup_escape(f"not finished: {call}"), classes="resume-call")
            with Horizontal(classes="modal-actions"):
                yield Button("Leave it", id="opt-leave", variant="default")
                yield Button("Continue", id="opt-continue", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#opt-leave" if self.unsolicited else "#opt-continue", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.finish(InterruptResponse(action=(event.button.id or "").removeprefix("opt-"), source="human"))
