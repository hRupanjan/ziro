"""Popup polish (C) — read-only informational modals: /help, /capability,
/model. Same visual family as SkillsModal/McpPanel: a ``ModalScreen`` with a
centered, bordered box (a screen-class rule, matching the F28 pickers'
``DEFAULT_CSS`` idiom), the shared ``.modal-title``/``.modal-hint``/
``.modal-actions`` chrome from ``ziro_cli/tui/styles.tcss``, and Esc closes.

All three are read-only surfaces — opening one never touches the runner, so
it is always safe to open even mid-turn. ``ModelPickerModal`` is the one
exception that can produce a MUTATION (a picked model id): it hands the
choice back via its dismiss value, and the caller (``ZiroTUI``) is
responsible for routing that through ``_defer_or_run`` — same pattern
``/user``'s picker already uses — so a mid-turn pick still waits for the
clean turn boundary a running turn needs.
"""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from rich.markup import escape
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.events import Click, Key, Paste
from textual.screen import ModalScreen
from textual.widgets import Button, Collapsible, Input, OptionList, Static
from textual.widgets.option_list import Option
from textual.worker import Worker, WorkerState

from ziro_cli.usage_report import PERIODS, Period, UsageReport

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ziro.state.fork import ForkPoint
    from ziro_cli.commands.registry import Command


class HelpModal(ModalScreen[None]):
    """/help: the grouped command list (same category grouping the old
    transcript-text renderer used) as a scrollable popup. Read-only."""

    BINDINGS = [("escape", "dismiss", "Close")]

    DEFAULT_CSS = """
    HelpModal { align: center middle; }
    #help-box { width: 84; max-width: 96%; height: auto; max-height: 80%;
                border: round $primary; background: $surface; padding: 1 2; }
    #help-list { height: auto; max-height: 24; margin-top: 1; }
    .help-category { text-style: bold; color: $secondary; margin-top: 1; }
    .help-category:first-of-type { margin-top: 0; }
    """

    def __init__(self, commands: "list[Command]", n_plugin: int = 0) -> None:
        super().__init__()
        self._commands = commands
        self._n_plugin = n_plugin

    def compose(self) -> ComposeResult:
        # The SAME grouping the REPL's transcript renderer (builtins._help)
        # consumes — one shared helper, so the two surfaces can never drift.
        from ziro_cli.commands.registry import group_commands_by_category

        with Vertical(id="help-box"):
            yield Static("Help", id="help-title", classes="modal-title")
            with VerticalScroll(id="help-list"):
                for cat, cmds in group_commands_by_category(self._commands):
                    yield Static(cat.capitalize(), classes="help-category")
                    for cmd in cmds:
                        usage = cmd.usage or f"/{cmd.name}"
                        alias = f" ({', '.join(cmd.aliases)})" if cmd.aliases else ""
                        yield Static(
                            f"  [cyan]{escape(usage.ljust(22))}[/cyan] {cmd.help}[dim]{alias}[/dim]",
                            classes="help-entry",
                        )
            hint = (
                f"Plugin commands: press # to browse ({self._n_plugin} available)."
                if self._n_plugin
                else "Plugin commands: none (enable one with /plugins)."
            )
            yield Static(hint, classes="help-category")
            yield Static(
                "↑↓ · PgUp/PgDn  scroll      Esc  close", classes="modal-hint"
            )
            with Horizontal(classes="modal-actions"):
                yield Button("Close", id="help-close", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)


class CapabilityListModal(ModalScreen[None]):
    """/capability (no arg): a read-only popup listing every registered
    capability (id, summary, on/off state). ``add``/``remove <id>`` still go
    through the shared CommandRegistry handler unchanged — this modal never
    mutates anything, so it is always safe to open, even mid-turn."""

    BINDINGS = [("escape", "dismiss", "Close")]

    DEFAULT_CSS = """
    CapabilityListModal { align: center middle; }
    #capability-box { width: 84; max-width: 96%; height: auto; max-height: 80%;
                       border: round $primary; background: $surface; padding: 1 2; }
    #capability-list { height: auto; max-height: 24; margin-top: 1; }
    .capability-entry { height: auto; margin-bottom: 1; padding-bottom: 1;
                         border-bottom: solid $secondary; }
    .capability-name { color: $foreground; text-style: bold; }
    .capability-desc { color: $text-muted; }
    """

    def __init__(self, manager: Any) -> None:
        super().__init__()
        self._manager = manager

    def compose(self) -> ComposeResult:
        with Vertical(id="capability-box"):
            yield Static("Capabilities", id="capability-title", classes="modal-title")
            with VerticalScroll(id="capability-list"):
                rows = self._rows()
                if rows:
                    for cid, summary, ready, enabled in rows:
                        if ready:
                            state = "[green]ready[/green]"
                        elif enabled:
                            state = "[yellow]on (not ready)[/yellow]"
                        else:
                            state = "[dim]off[/dim]"
                        with Vertical(classes="capability-entry"):
                            yield Static(f"[b]{cid}[/b]  {state}", classes="capability-name")
                            if summary:
                                yield Static(summary, classes="capability-desc")
                else:
                    yield Static("No capabilities registered.")
            yield Static("Esc  close", classes="modal-hint")
            with Horizontal(classes="modal-actions"):
                yield Button("Close", id="capability-close", variant="primary")

    def _rows(self) -> "list[tuple[str, str, bool, bool]]":
        """(id, summary, ready, enabled) per capability. ``status()`` is the
        same source the REPL's /capability list path reads; the summary text
        comes from the registry descriptor — best-effort, since a stand-in
        manager (e.g. the voice-setup probe fake) may expose neither."""
        try:
            statuses = self._manager.status()
        except Exception:  # noqa: BLE001 — never let an unfamiliar manager crash the popup
            return []
        summaries: dict[str, str] = {}
        try:
            summaries = {c.id: c.summary for c in self._manager.registry.all()}
        except Exception:  # noqa: BLE001 — optional enrichment only
            pass
        return [
            (cid, summaries.get(cid, ""), bool(getattr(st, "ready", False)),
             bool(getattr(st, "enabled", False)))
            for cid, st in statuses.items()
        ]

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)


class UsageModal(ModalScreen[None]):
    """Per-chat and per-home token and cost stats."""

    BINDINGS = [
        ("escape", "dismiss", "Close"), ("r", "refresh", "Refresh"),
        ("left", "move(-1)", "Previous period"), ("right", "move(1)", "Next period"),
    ]
    DEFAULT_CSS = """
    UsageModal { align: center middle; }
    #usage-box { width: 90; max-width: 96%; height: auto; max-height: 90%;
                 border: round $primary; background: $surface; padding: 1 2; }
    #usage-periods { height: 1; margin-top: 1; }
    .usage-period { width: auto; height: 1; padding: 0 1; }
    .usage-period:hover { background: $panel; }
    .usage-period.selected { color: $accent; text-style: bold reverse; }
    #usage-list { height: auto; max-height: 60vh; margin-top: 1; scrollbar-gutter: stable; }
    """
    LABELS = ("This chat", "Today", "7 days", "30 days", "All")

    def __init__(self, thread_id: str, period: Period = "chat") -> None:
        super().__init__()
        self._tid = thread_id
        self.period = period
        self._report: UsageReport | None = None
        self._reader: Worker[UsageReport | str] | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="usage-box"):
            yield Static("Usage", classes="modal-title")
            with Horizontal(id="usage-periods"):
                for period, label in zip(PERIODS, self.LABELS):
                    yield Static(label, id=f"usage-{period}", classes="usage-period")
            with VerticalScroll(id="usage-list"):
                yield Static("Reading…", id="usage-body", markup=False)
            yield Static("←/→ period      r refresh      Esc close", id="usage-hint", classes="modal-hint")

    def on_mount(self) -> None:
        self.action_refresh()

    def action_move(self, step: int) -> None:
        index = PERIODS.index(self.period) + step
        if 0 <= index < len(PERIODS):
            self._select(PERIODS[index])

    @on(Click, ".usage-period")
    def _clicked(self, event: Click) -> None:
        for period in PERIODS:
            if event.widget is self.query_one(f"#usage-{period}"):
                self._select(period)
                return

    def _select(self, period: Period) -> None:
        if self.period != period:
            self.period = period
            self._report = None
            self.query_one("#usage-body", Static).update("")
            self.query_one("#usage-list", VerticalScroll).scroll_home(animate=False)
            self.action_refresh()

    def action_refresh(self) -> None:
        from ziro_cli.usage_report import UsageReadError, read_usage

        period = self.period
        for item in self.query(".usage-period"):
            item.set_class(item.id == f"usage-{period}", "selected")

        def read() -> UsageReport | str:
            try:
                return read_usage(period, thread_id=self._tid)
            except UsageReadError as exc:
                return f"Usage cannot be read: {exc}."

        self._reader = self.run_worker(read, thread=True, exclusive=True, group="usage")

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        # A cancelled thread can finish even after we switch away and back.
        if self._reader is None or event.worker is not self._reader or event.state != WorkerState.SUCCESS:
            return
        result = self._reader.result
        if isinstance(result, str):
            self._report = None
            self.query_one("#usage-body", Static).update(result)
        else:
            self._report = result
            self._paint()

    def on_resize(self) -> None:
        self.call_after_refresh(self._paint)

    def _paint(self) -> None:
        from ziro_cli.usage_report import render_usage

        body = self.query_one("#usage-body", Static)
        width = body.content_size.width
        compact = width < 42
        labels = ("Chat", "Today", "7d", "30d", "All") if compact else self.LABELS
        for item, label in zip(self.query(".usage-period").results(Static), labels):
            item.update(label)
        hint = "←/→ period  r refresh  Esc close" if compact else "←/→ period      r refresh      Esc close"
        self.query_one("#usage-hint", Static).update(hint)
        if self._report and width:
            theme = self.app.current_theme
            styles = (theme.success or "green", theme.accent or "yellow", theme.foreground or "cyan")
            body.update(render_usage(self._report, width=width, styles=styles))


class TasksModal(ModalScreen[None]):
    """/tasks: the current thread's background shells + subagents as a popup
    instead of transcript text. Read-only, so it is safe to open mid-turn.
    Renders ``_tasks_command_text`` verbatim — one formatter shared with the
    REPL path, so the two surfaces can never drift. ``r`` re-reads it (the
    listing is a live snapshot; there is no auto-refresh)."""

    BINDINGS = [("escape", "dismiss", "Close"), ("r", "refresh", "Refresh")]

    DEFAULT_CSS = """
    TasksModal { align: center middle; }
    #tasks-box { width: 84; max-width: 96%; height: auto; max-height: 80%;
                 border: round $primary; background: $surface; padding: 1 2; }
    #tasks-list { height: auto; max-height: 24; margin-top: 1; }
    """

    def __init__(self, thread_id: str) -> None:
        super().__init__()
        # NOT ``self._thread_id``: Textual's MessagePump already owns that name
        # (the int id of the thread the pump runs on) and clobbering it breaks
        # message dispatch.
        self._tid = thread_id

    def compose(self) -> ComposeResult:
        with Vertical(id="tasks-box"):
            yield Static("Background tasks", id="tasks-title", classes="modal-title")
            with VerticalScroll(id="tasks-list"):
                # markup=False: the listing carries literal ``[running]`` /
                # ``[finished]`` state brackets, which Rich markup would eat.
                yield Static(self._text(), id="tasks-body", markup=False)
            yield Static("r  refresh      Esc  close", classes="modal-hint")
            with Horizontal(classes="modal-actions"):
                yield Button("Close", id="tasks-close", variant="primary")

    def _text(self) -> str:
        from ziro_cli.commands.builtins import _tasks_command_text

        return _tasks_command_text(self._tid)

    def action_refresh(self) -> None:
        self.query_one("#tasks-body", Static).update(self._text())

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)


class CodeModal(ModalScreen[None]):
    """The code of each ``run_code`` call in the transcript (F60), one of them open. Read-only."""

    BINDINGS = [("escape", "dismiss", "Close"), ("f2", "dismiss", "Close")]

    DEFAULT_CSS = """
    CodeModal { align: center middle; }
    #code-box { width: 110; max-width: 96%; height: auto; max-height: 90%;
                border: round $primary; background: $surface; padding: 1 2; }
    #code-list { height: auto; max-height: 60vh; margin-top: 1; }
    """

    def __init__(self, scripts: "Sequence[str]", opened: int) -> None:
        super().__init__()
        self._scripts, self._opened = list(scripts), opened

    def compose(self) -> ComposeResult:
        with Vertical(id="code-box"):
            yield Static("Code the agent ran", id="code-title", classes="modal-title")
            with VerticalScroll(id="code-list"):
                for i, code in enumerate(self._scripts):
                    with Collapsible(title=f"Script {i + 1}, {len(code.splitlines())} lines", collapsed=i != self._opened):
                        yield Static(code, classes="script-text", markup=False)
            yield Static("Tab moves · Enter opens and closes · Esc closes", classes="modal-hint")

    def on_mount(self) -> None:
        chosen = list(self.query(Collapsible))[self._opened]
        chosen.query_one("CollapsibleTitle").focus()
        self.call_after_refresh(chosen.scroll_visible, top=True, animate=False)


class FilterInput(Input):
    """Keep focus in the filter while moving the highlight in its list."""

    def on_key(self, event: Key) -> None:
        if event.key in ("up", "down"):
            event.stop()
            options = self.screen.query_one(OptionList)
            if event.key == "up":
                options.action_cursor_up()
            else:
                options.action_cursor_down()

    def on_paste(self, event: Paste) -> None:
        if self.has_class("login-filter"):
            event.stop()
            event.prevent_default()

    def action_paste(self) -> None:
        if not self.has_class("login-filter"):
            super().action_paste()


class ModelPickerModal(ModalScreen[str | None]):
    """Filter the provider's list or enter a model id. Ollama requires an installed model."""

    BINDINGS = [("escape", "dismiss", "Cancel"), ("ctrl+y", "use_typed", "Use typed model")]
    DEFAULT_CSS = """
    ModelPickerModal { align: center middle; }
    ModelPickerModal #model-box { width: 70; max-width: 96%; height: auto; max-height: 100%;
        padding: 0 2; border: round $primary; background: $surface; }
    ModelPickerModal #model-title { color: $primary; text-style: bold; }
    ModelPickerModal #model-hint { color: $text-muted; }
    ModelPickerModal #model-list { height: auto; max-height: 50vh; min-height: 2; margin: 0; }
    """

    def __init__(self, current: str | None = None, provider: str | None = None, *,
                 models: list[str] | None = None, notes: dict[str, str] | None = None,
                 login: bool = False) -> None:
        super().__init__()
        self._current = current
        self._provider = provider
        self._all_models = list(dict.fromkeys(models)) if models is not None else None
        self._notes = notes or {}
        self._login = login
        self._installed_only = False
        if provider == "ollama":
            from ziro.llm.custom import CustomCapabilities
            from ziro.llm.registry import get_provider

            # An older user-defined entry may also be called "ollama".
            self._installed_only = not isinstance(get_provider(provider).capabilities, CustomCapabilities)

    def compose(self) -> ComposeResult:
        with Vertical(id="model-box"):
            title = f"Model · {self._provider}" if self._login else f"Model · current: {self._current or 'env default'}"
            yield Static(title, markup=False, id="model-title")
            yield FilterInput(placeholder="Filter installed models" if self._installed_only
                              else "Filter, or type a custom model id", id="model-filter",
                              classes="login-filter" if self._login else "")
            yield OptionList(id="model-list", markup=False)
            yield Static("Loading models…", id="model-hint")

    def on_mount(self) -> None:
        self.query_one(Input).focus()
        if self._all_models is None:
            self.run_worker(self._load())
        else:
            self._refresh_options("")

    def _read_models(self) -> list[str]:
        from ziro.llm.capabilities import list_models
        from ziro_cli.onboarding.login import usable_model

        try:
            models = list_models(self._provider)
        except Exception:  # an offline catalog still allows a typed model
            models = []
        if self._login and self._current and not self._installed_only:
            models = [self._current, *models]
        return [model for model in dict.fromkeys(models) if usable_model(model)]

    async def _load(self) -> None:
        models = await asyncio.to_thread(self._read_models)
        if self.is_current:
            self._all_models = models
            self._refresh_options(self.query_one(Input).value)

    def _refresh_options(self, filt: str) -> None:
        if self._all_models is None:
            return
        ol = self.query_one(OptionList)
        ol.clear_options()
        value = filt.strip()
        needle = value.lower()
        shown = [model for model in self._all_models if needle in model.lower()][:200]
        if value in self._all_models and value not in shown:
            shown[-1] = value
        ol.add_options(Option(m + self._notes.get(m, ""), id=m) for m in shown)
        hint = "↑↓ pick · Enter apply · Esc cancel"
        if shown:
            preferred = value if value in shown else self._current
            ol.highlighted = shown.index(preferred) if preferred in shown else 0
            ol.scroll_to_highlight()
            if value and value not in shown and not self._installed_only:
                hint += " · Ctrl+Y use typed id"
        self.query_one("#model-hint", Static).update(hint)

    def on_input_changed(self, event: Input.Changed) -> None:
        self._refresh_options(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        value = event.value.strip()
        ol = self.query_one(OptionList)
        if self._all_models is not None and value in self._all_models:
            self.dismiss(value)
        elif ol.highlighted is not None:
            ol.action_select()
        else:
            self.action_use_typed()

    def action_use_typed(self) -> None:
        from ziro_cli.onboarding.login import usable_model

        value = self.query_one(Input).value.strip()
        if not self._installed_only and usable_model(value):
            self.dismiss(value)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(str(event.option.id))


class ForkPickerModal(ModalScreen[str | None]):
    """/fork pick (F44): the thread's turn-closing agent replies, latest available highlighted.
    A reply whose original chat was deleted is listed disabled (dim, skipped, not selectable)
    with a footer note. Enter dismisses the picked reply's message id; Esc dismisses ``None``.
    The caller runs the fork (it touches the runner); this modal never does."""

    BINDINGS = [("escape", "dismiss", "Cancel")]

    DEFAULT_CSS = """
    ForkPickerModal { align: center middle; }
    #fork-box { width: 70; max-width: 96%; height: auto; padding: 1 3;
                border: round $primary; background: $surface; }
    #fork-list { max-height: 14; margin: 1 0; }
    """

    def __init__(self, points: "Sequence[ForkPoint]") -> None:
        super().__init__()
        self._points = list(points)

    def compose(self) -> ComposeResult:
        with Vertical(id="fork-box"):
            yield Static("Fork from an agent reply", id="fork-title", classes="modal-title")
            # markup=False: previews are model text and may carry literal [brackets]
            yield OptionList(
                *(Option(f"{p.n}. {p.preview}" + ("" if p.available else " (unavailable)"),
                         id=p.message_id, disabled=not p.available) for p in self._points),
                id="fork-list", markup=False,
            )
            yield Static("↑↓ pick · Enter fork · Esc cancel", classes="modal-hint")
            if not all(p.available for p in self._points):
                from ziro.state.fork import ORIGIN_DELETED_NOTE

                yield Static(ORIGIN_DELETED_NOTE, id="fork-note", classes="modal-hint")

    def on_mount(self) -> None:
        ol = self.query_one("#fork-list", OptionList)
        available = [i for i, p in enumerate(self._points) if p.available]
        if available:
            ol.highlighted = available[-1]
        ol.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(str(event.option.id))


class SideAnswerModal(ModalScreen[None]):
    """/side (F44): a side question and its answer above the prompt, with the
    earlier side Q&As of this thread dimmed above it. Read-only and never saved;
    the caller fills the answer in when the model call returns."""

    BINDINGS = [Binding("escape", "dismiss"), Binding("enter", "dismiss"), Binding("space", "dismiss")]

    DEFAULT_CSS = """
    SideAnswerModal { align: center bottom; }
    #side-box { width: 90; max-width: 96%; height: auto; max-height: 80%; padding: 1 2;
                margin-bottom: 4; border: round $primary; background: $surface; }
    #side-list { height: auto; max-height: 20; margin-top: 1; }
    .side-earlier { color: $text-muted; }
    #side-question { text-style: bold; margin-top: 1; }
    """

    def __init__(self, earlier: "Sequence[tuple[str, str]]", question: str, answer: str | None) -> None:
        super().__init__()
        self._earlier = list(earlier)
        self._question = question
        self._answer = answer

    def compose(self) -> ComposeResult:
        with Vertical(id="side-box"):
            yield Static("Side question (not saved)", id="side-title", classes="modal-title")
            with VerticalScroll(id="side-list"):
                # markup=False: questions and answers are user and model text with literal [brackets]
                for q, a in self._earlier:
                    yield Static(f"Q: {q}", classes="side-earlier", markup=False)
                    yield Static(f"A: {a}", classes="side-earlier", markup=False)
                yield Static(f"Q: {self._question}", id="side-question", markup=False)
                yield Static(self._answer if self._answer is not None else "Thinking...",
                             id="side-answer", markup=False)
            yield Static("Space, Enter or Esc closes", classes="modal-hint")

    def on_mount(self) -> None:
        if self._answer is not None:  # arrived between compose and mount
            self.set_answer(self._answer)

    def set_answer(self, text: str) -> None:
        # Kept for on_mount: the answer may arrive before the overlay mounts; a no-op once dismissed.
        self._answer = text
        try:
            self.query_one("#side-answer", Static).update(text)
        except NoMatches:
            pass

    def set_error(self, text: str) -> None:
        self.set_answer(text)


class ConfirmModal(ModalScreen[bool]):
    """A reusable destructive-action confirm (first use: thread deletion).
    Same visual family as the read-only modals above: a centered bordered box,
    the shared ``.modal-title``/``.modal-actions`` chrome. A message ``Static``
    plus ``[Delete]`` (error variant) / ``[Cancel]`` buttons; Esc = Cancel.
    Dismisses ``True`` on Delete, ``False`` on Cancel/Esc."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    ConfirmModal { align: center middle; }
    #confirm-box { width: 60; max-width: 96%; height: auto;
                   border: round $primary; background: $surface; padding: 1 2; }
    #confirm-message { padding-top: 1; }
    """

    def __init__(self, message: str, *, title: str = "Confirm") -> None:
        super().__init__()
        self._message = message
        self._title = title

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static(self._title, id="confirm-title", classes="modal-title")
            yield Static(self._message, id="confirm-message")
            with Horizontal(classes="modal-actions"):
                yield Button("Cancel", id="confirm-cancel")
                yield Button("Delete", id="confirm-delete", variant="error")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm-delete")

    def action_cancel(self) -> None:
        self.dismiss(False)
