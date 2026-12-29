"""Read-only render widgets for the Ziro TUI (F12).

None of these mutate ``AgentState`` — they only *paint* what the stream/result
already produced:

- :class:`TranscriptLog` — the append-only scrollback: user lines, the committed
  reasoning summary / inline tool feed / final assistant markdown.
- :class:`LiveTurn` — the mutable in-flight tail (the streaming reasoning OR
  answer span); finished spans commit into the ``TranscriptLog``.
- :class:`SidePane` — bound to ``AgentState.todos`` + ``AgentState.active_tools``.
- :class:`StatusFooter` — agent · thread · model · token usage.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Literal

from rich.padding import Padding
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.markup import escape as markup_escape
from textual.message import Message
from textual.widgets import RichLog, Static, TextArea

from ziro_cli.tui.theme import ThemedMarkdown, active
from ziro.core.paths import WORKSPACE_ROOT
from ziro.core.ui_prefs import get_show_thread_in_footer
from ziro.plugins.text import printable_ascii

if TYPE_CHECKING:
    from collections.abc import Sequence

    from textual.timer import Timer

    from ziro_cli.commands.registry import Command
    from ziro.compaction.models import CompactionConfig
    from ziro.compaction.window import BudgetGauge
    from ziro_cli.tui.store import UIStore


def escape_markup(value: object) -> str:
    """Escape EVERY ``[`` so data (thread titles, agent/model ids) can never inject
    Textual markup into a header/footer built as a markup string.

    ``rich.markup.escape`` AND ``textual.markup.escape`` only escape *recognised
    complete tags*, so a lone ``[Context: …`` (uppercase, unclosed — e.g. a plugin
    fallback title) slips through them, yet Textual's own ``visualize`` render parser
    then treats it as an open tag against a later ``]`` and raises ``MarkupError`` —
    crashing the footer (and the app on resume). Escaping every ``[`` to ``\\[`` (a
    literal ``[`` in Textual markup) is the robust fix; verified through the real
    ``Static.update`` path against both escape helpers, which do NOT prevent the crash."""
    return str(value).replace("[", r"\[")


def log_escape(value: object) -> str:
    """Escape data for a Rich markup string written to the ``TranscriptLog`` (a ``RichLog``).

    ``escape_markup`` is right for Textual widgets, but Rich reads ``\\[`` as an escaped bracket only when
    the backslashes before it are ODD in number: plugin text holding ``\\[link=...]`` turned the escape into a
    literal backslash plus a LIVE tag (a clickable link), and a trailing backslash swallowed the closing tag
    the caller appends. Every backslash run that precedes a ``[`` or the end of the text is doubled first,
    so each ``[`` is a literal and no tag is live. Text that is not markup at all should be written as a
    ``rich.text.Text`` instead."""
    return re.sub(r"(\\*)(\[|$)", lambda m: m.group(1) * 2 + (r"\[" if m.group(2) else ""), str(value))


_VERSION_CACHE: str | None = None


def _ziro_version() -> str:
    """Short ``vMAJOR.MINOR.PATCH`` badge from ziro-core's version. Cached; never
    raises (a source checkout without version metadata → ``vdev``)."""
    global _VERSION_CACHE
    if _VERSION_CACHE is not None:
        return _VERSION_CACHE
    try:
        # ziro re-exports only __version__ (not __version_tuple__) — importing
        # the tuple from the package raises and would pin the badge to "vdev".
        from ziro import __version__
        if __version__.startswith("0.0.0"):
            _VERSION_CACHE = "vdev"
        else:
            _VERSION_CACHE = "v" + ".".join(__version__.split("+")[0].split(".")[:3])
    except Exception:  # noqa: BLE001 — no metadata / editable checkout
        _VERSION_CACHE = "vdev"
    return _VERSION_CACHE


class ChatInput(TextArea):
    """Multiline chat input.

    Behaves like a one-line prompt that grows: **Enter submits** the turn, while
    **Shift+Enter** (or **Ctrl+J**, for terminals that fold Shift+Enter into a bare
    Enter) inserts a newline. Exposes a ``value`` property + a ``Submitted`` message
    so it stays a drop-in for the single-line ``Input`` the TUI used before."""

    # Alt+V too: some terminals keep Ctrl+V for their own paste (Claude Code
    # uses the same pair).
    BINDINGS = [Binding("alt+v", "paste", "Paste", show=False)]

    class Submitted(Message):
        """Posted on Enter. Mirrors ``Input.Submitted`` (``.input`` + ``.value``)."""

        def __init__(self, widget: "ChatInput", value: str) -> None:
            self.input = widget
            self.value = value
            super().__init__()

    def __init__(self, *, placeholder: str = "", id: str | None = None) -> None:
        super().__init__(
            id=id,
            placeholder=placeholder,
            compact=True,           # no built-in border/gutter — the stylesheet owns it
            soft_wrap=True,         # wrap long lines instead of scrolling sideways
            show_line_numbers=False,
            tab_behavior="focus",   # Tab leaves the box (the popup intercepts it when open)
        )

    @property
    def value(self) -> str:
        return self.text

    @value.setter
    def value(self, text: str) -> None:
        self.load_text(text)
        self.move_cursor(self.document.end)

    async def _on_key(self, event: events.Key) -> None:
        # Enter submits; Shift+Enter / Ctrl+J insert a newline. Everything else
        # (printable keys, cursor moves) goes to the normal TextArea handling.
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self.post_message(self.Submitted(self, self.text))
            return
        if event.key in ("shift+enter", "ctrl+j"):
            event.stop()
            event.prevent_default()
            self.insert("\n")
            return
        await super()._on_key(event)

    async def _on_paste(self, event: events.Paste) -> None:
        # Dropping a file on the terminal pastes its path; make it an @ reference
        # (the parser decides what is allowed). Any other paste is untouched:
        # Textual then runs TextArea._on_paste itself (it dispatches per MRO
        # class unless prevent_default), so no super() call here. An empty
        # paste is what VS Code sends for Ctrl+V with an image on the clipboard.
        if self.read_only:
            return
        refs = self._clipboard_refs() if not event.text else paste_as_refs(event.text, WORKSPACE_ROOT)
        if refs is None:
            return
        event.stop()
        event.prevent_default()
        self._insert_refs(refs)

    def action_paste(self) -> None:
        """Ctrl+V / Alt+V: an image (or files) on the OS clipboard becomes an
        ``@`` reference; otherwise Textual's own paste of text copied in-app."""
        if self.read_only:
            return
        refs = self._clipboard_refs()
        if refs is None:
            super().action_paste()
        else:
            self._insert_refs(refs)

    def _clipboard_refs(self) -> str | None:
        from ziro_cli.tui import clipboard

        # ponytail: reads the clipboard on the UI thread (milliseconds locally);
        # move to a worker if a slow clipboard owner ever stalls typing.
        paths, note = clipboard.clipboard_paths()
        if note:
            self.notify(note, severity="warning")
        if not paths:
            return None
        return paste_as_refs(" ".join(f'"{p}"' for p in paths), WORKSPACE_ROOT)

    def _insert_refs(self, refs: str) -> None:
        row, col = self.cursor_location
        before = self.document.get_line(row)[:col]
        self.insert(refs if not before or before[-1].isspace() else " " + refs)


class HeaderWorkspace(Static):
    """Left header region: the workspace path, middle-truncated to keep the drive +
    basename visible (``d:\\…\\deepagent_test``). Static after mount."""

    last_text: str = ""
    _path: str = ""
    MAX = 40  # target character width before eliding

    def _bind_store(self, store: "UIStore") -> None:
        """Re-bake the muted color when the theme changes (mirrors HeaderBar)."""
        self.watch(
            store, "theme",
            lambda _v: self.set_path(self._path) if self._path else None,
            init=False,
        )

    def set_path(self, path: str) -> None:
        self._path = str(path)
        text = self._elide(self._path)
        muted = active().muted
        self.last_text = f"[{muted}]{escape_markup(text)}[/{muted}]"
        self.update(self.last_text)

    def _elide(self, s: str) -> str:
        if len(s) <= self.MAX:
            return s
        keep = self.MAX - 1  # room for the ellipsis
        head = keep // 2
        tail = keep - head
        return f"{s[:head]}…{s[-tail:]}"


class HeaderBrand(Static):
    """Upper-LEFT header cell: the ``ZIRO`` wordmark + version. Repaints once if the
    background update check (``ziro.core.update_check``) finds a newer PyPI release,
    appending an ``↑ vX.Y.Z`` upgrade hint in the accent color beside the version."""

    last_text: str = ""
    _update_latest: str | None = None

    def on_mount(self) -> None:
        self._paint_brand()

    def _paint_brand(self) -> None:
        # NB: name deliberately not ``_render`` — Textual's Widget._render() is its
        # internal render hook (returns a Visual); overriding it blanks the widget.
        text = f"[b]ZIRO[/b] [dim]{_ziro_version()}[/dim]"
        if self._update_latest is not None:
            text += f"  [{active().primary}]↑ {self._update_latest}[/]"
        self.last_text = text
        self.update(text)

    def set_update(self, short_latest: str) -> None:
        """Show ``↑ <short_latest>`` beside the version (idempotent repaint)."""
        self._update_latest = short_latest
        self._paint_brand()


class HeaderBar(Static):
    """Upper-RIGHT header cell: ``<flavour> › <agent>`` (the session identity).

    The model, provider, and effort are deliberately omitted — the footer already
    carries them. The wordmark + version live in :class:`HeaderBrand` (upper-left);
    this cell is right-aligned by the stylesheet. Colors follow the active theme."""

    last_text: str = ""

    def _bind_store(self, store: "UIStore") -> None:
        """Repaint the header when session identity changes."""
        def _session(_v: object = None) -> None:
            self.set_session(
                agent=store.agent_name or "-",
                model=store.model or "-",
                effort=store.effort or None,
                flavour=store.flavour or None,
                provider=store.provider or None,
            )
        for field in ("agent_name", "flavour", "model", "effort", "provider"):
            self.watch(store, field, _session, init=False)
        # Re-render with the new palette when the theme changes (active() colors
        # are baked into the markup, so we must re-run set_session on every change).
        self.watch(store, "theme", _session, init=False)

    def set_session(self, *, agent: str, model: str,
                    effort: str | None = None, flavour: str | None = None,
                    provider: str | None = None) -> None:
        # Upper-right identity: ``<flavour> › <agent>``. Model/provider/effort are
        # DELIBERATELY omitted — the footer already carries them, so repeating them
        # here is pure noise; the wordmark+version live in HeaderBrand. They stay in
        # the signature so the store binding (and existing callers) don't change.
        # Escape EVERY '[' in data — see ``escape_markup``; only our tags are markup.
        del model, effort, provider  # intentionally unused (kept in signature)
        primary = active().primary
        steel = active().secondary
        # The flavour is the top-level container — an amber badge before the agent it
        # scopes (``flavour › agent``). Omitted when unset.
        fl = f"[b][{primary}]{escape_markup(flavour)}[/{primary}][/b] [dim]›[/dim] " if flavour else ""
        text = f"{fl}[{steel}]{escape_markup(agent)}[/{steel}]"
        self.last_text = text
        self.update(text)


class TranscriptLog(RichLog):
    """Append-only scrollback. A turn commits into it at span boundaries: the
    collapsed reasoning summary (:meth:`commit_reasoning`), the inline tool feed
    (:meth:`commit_tool_start` / :meth:`commit_tool_end`), and the final assistant
    reply as markdown (:meth:`add_agent`). The live streaming tail lives in the
    separate :class:`LiveTurn` widget, not here.

    **Follow-the-bottom behaviour (scroll control).** ``RichLog.auto_scroll`` jumps
    to the bottom on *every* write, which yanks the view down out from under a user
    who has scrolled up to read while a long turn finishes. Instead we *follow* only
    when the reader is already at the bottom: a late write (the final reply, a status
    line) keeps the user's position if they have scrolled up, and resumes following
    once they scroll back down. A new user turn (:meth:`add_user`) always returns to
    the bottom — that is the one write the sender wants to see land.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("markup", True)
        kwargs.setdefault("wrap", True)
        super().__init__(*args, **kwargs)
        # Following the bottom is STATE, not geometry. The live tail below this
        # log grows while a reply streams, shrinking this viewport without moving
        # scroll_y, so "scroll_y >= max_scroll_y" read False mid-turn and the
        # final reply was written below the fold (seen in e2e: reply in the
        # checkpoint, not on screen until a terminal resize).
        self._follow = True
        self.scripts: list[str] = []  # the code of every run_code call shown here

    def clear(self) -> "TranscriptLog":
        self.scripts.clear()
        super().clear()
        return self

    def _at_bottom(self) -> bool:
        """True while the reader follows the bottom (has not scrolled up)."""
        return self._follow

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        # A scroll (the reader's, or our own pin) decides following; a viewport
        # resize does not move scroll_y, so it cannot fake a scroll-up.
        self._follow = new_value >= self.max_scroll_y - 1

    def on_resize(self, event: events.Resize) -> None:
        super().on_resize(event)
        if self._follow:
            self._pin_bottom()

    def _pin_bottom(self) -> None:
        """Jump to the bottom NOW.

        ``immediate=True`` because Textual otherwise defers the scroll until after
        the next screen refresh, leaving the view behind the content it was asked to
        follow. ``RichLog`` keeps ``virtual_size`` current on every write, so there
        is nothing to wait for. Before the widget is sized its writes are deferred
        renders — no viewport to scroll (and no app to scroll it).
        """
        if self.is_mounted:
            self.scroll_end(animate=False, immediate=True)

    def write(self, content: Any, *args: Any, **kwargs: Any) -> "TranscriptLog":
        """Write, but only auto-scroll when the reader is already at the bottom.

        Captures the at-bottom state *before* the write (so growth doesn't fake
        it), suppresses ``RichLog``'s own auto-scroll, then re-pins only if we
        were following. An explicit ``scroll_end=`` (rare) is honoured verbatim.

        ``scroll_end`` may arrive as a keyword OR — when Textual replays a
        ``DeferredRender`` queued before the widget was first sized — as the 4th
        positional after ``content`` (RichLog order: width, expand, shrink,
        scroll_end, animate). Force it to ``False`` in whichever slot it holds;
        adding ``scroll_end=False`` as a kwarg *alongside* a positional one
        raises ``TypeError: got multiple values for 'scroll_end'``.
        """
        arglist = list(args)
        if "scroll_end" in kwargs:
            explicit = kwargs["scroll_end"]
            kwargs["scroll_end"] = False  # never let RichLog force the scroll itself
        elif len(arglist) >= 4:           # scroll_end arrived positionally (deferred replay)
            explicit = arglist[3]
            arglist[3] = False
        else:
            explicit = None
            kwargs["scroll_end"] = False
        follow = self._at_bottom() if explicit is None else bool(explicit)
        super().write(content, *arglist, **kwargs)
        if follow:
            self._pin_bottom()
        return self

    def add_user(self, text: str) -> None:
        amber = active().primary

        # Write the rows without per-line scrolling, then scroll ONCE — a new turn
        # always returns to the bottom (the sender wants to see it land), and one
        # scroll per turn keeps repaints minimal.
        self.write("", scroll_end=False)  # blank-line rhythm between turns
        self.write(f"[b][{amber}]you[/{amber}][/b]", scroll_end=False)
        self.write(ThemedMarkdown(text), scroll_end=False)
        self._pin_bottom()

    def add_agent(self, text: str) -> None:
        steel = active().secondary

        # A turn ended: render the final reply. Decide follow ONCE (were we at the
        # bottom before the reply landed?), write the rows quietly, then scroll a
        # single time only if we were following.
        follow = self._at_bottom()
        self.write("", scroll_end=False)
        self.write(f"[b][{steel}]agent[/{steel}][/b]", scroll_end=False)
        self.write(ThemedMarkdown(text), scroll_end=False)
        if follow:
            self._pin_bottom()

    def commit_reasoning(self, seconds: float) -> None:
        """Append the collapsed one-line reasoning summary to scrollback."""
        secs = max(1, round(seconds))
        self.write(f"[dim italic]⏿ thought for {secs}s[/dim italic]")

    def commit_tool_start(self, name: str, args: str) -> None:
        """Append the inline tool-call line (persists in scrollback), preceded by a
        blank line so consecutive tool calls read as separate blocks (not a wall)."""
        steel = active().secondary
        call = f"{name}({args})" if args else f"{name}()"
        self.write("", scroll_end=False)  # separator before each tool-call block
        self.write(f"[{steel}]⏺[/{steel}] {markup_escape(call)}")

    def commit_tool_end(self, status: str, preview: str) -> None:
        """Append the tool-result line under its call."""
        color = active().error if status == "error" else "dim"
        text = preview or ("error" if status == "error" else "done")
        self.write(f"  [{color}]⎿ {markup_escape(text)}[/{color}]")

    def commit_code(self, code: str) -> None:
        """Append a script's code as one line that opens it (F60)."""
        self.scripts.append(code)
        n = len(code.splitlines())
        self.write(f"  [dim]▸ {n} line{'' if n == 1 else 's'} of code · "
                   f"[u][@click=app.show_code({len(self.scripts) - 1})]open[/][/u] (F2)[/dim]")

    def commit_code_call(self, name: str, args: str, status: str, reason: str) -> None:
        """Append one call a script made, under its run_code line."""
        ended = "ok" if status == "ok" else f"failed: {reason}"
        color = "dim" if status == "ok" else active().error
        # padding, not spaces: a long reason wraps under its own call
        self.write(Padding.indent(Text(f"{name} {args}: {ended}", style=color), 4))


class LiveTurn(Static):
    """The mutable in-progress-turn region: shows the single streaming span
    (reasoning OR answer) currently in flight. Finished spans commit into the
    TranscriptLog; this widget only ever holds the growing tail. Hidden when idle.

    Rendered as a Rich ``Text`` (not markup) so model/tool text containing '[' is
    never mis-parsed as console markup."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__("", *args, **kwargs)
        self._reasoning: str = ""
        self._answer: str = ""

    def on_mount(self) -> None:
        self.display = False

    @property
    def has_reasoning(self) -> bool:
        return bool(self._reasoning)

    @property
    def has_answer(self) -> bool:
        return bool(self._answer)

    def push_reasoning(self, text: str) -> None:
        self._reasoning += text
        self._repaint()

    def push_answer(self, text: str) -> None:
        self._answer += text
        self._repaint()

    def take_reasoning(self) -> str:
        r, self._reasoning = self._reasoning, ""
        self._repaint()
        return r

    def take_answer(self) -> str:
        a, self._answer = self._answer, ""
        self._repaint()
        return a

    def clear(self) -> None:
        self._reasoning = ""
        self._answer = ""
        self.display = False
        self.update("")

    def _repaint(self) -> None:
        if self._answer:
            self.display = True
            self.update(Text(self._answer))
        elif self._reasoning:
            self.display = True
            self.update(Text(self._reasoning, style="italic dim"))
        else:
            self.display = False
            self.update("")


class SidePane(Static):
    """Bound to ``AgentState.todos`` + ``AgentState.active_tools`` (read-only)."""

    #: Last text passed to ``update`` — exposed for tests/inspection.
    last_text: str = ""

    def _bind_store(self, store: "UIStore") -> None:
        """Repaint from the store whenever todos, active_tools or active_plugins change."""
        def _repaint(_value: object = None) -> None:
            self.update_state(
                list(store.todos), list(store.active_tools), list(store.active_plugins),
                list(store.lsp_servers))
        self.watch(store, "todos", _repaint, init=False)
        self.watch(store, "active_tools", _repaint, init=False)
        self.watch(store, "active_plugins", _repaint, init=False)
        self.watch(store, "lsp_servers", _repaint, init=False)
        # Re-render with the new palette when the theme changes (active() colors
        # are baked into update_state markup, so repaint from current store values).
        self.watch(store, "theme", _repaint, init=False)

    def update_state(self, todos: list, active_tools: list[str],
                     active_plugins: "Sequence[str]" = (),
                     lsp_servers: "Sequence[tuple[str, str]]" = ()) -> None:
        p = active()

        # Canonical status vocabulary (app/tasks/render.py / _VALID_STATUS):
        # pending | in_progress | done | cancelled. The bracketed mark chars are
        # kept byte-for-byte (bug-63 guard); only color markup wraps them.
        style = {
            "in_progress": ("~", p.primary),
            "done": ("✓", p.secondary),
            "cancelled": ("-", p.muted),
        }
        lines: list[str] = [f"[b][{p.secondary}]Todos[/{p.secondary}][/b]"]
        if todos:
            for t in todos:
                status = t.get("status") if isinstance(t, dict) else None
                mark, color = style.get(status or "", (" ", None))
                content = t.get("content", "") if isinstance(t, dict) else str(t)
                # Wrap the whole "[mark] content" span in one color so the canonical
                # "[✓] finished" substring stays contiguous (bug-63 guard) while the
                # row still reads in its status color.
                row = f"[{mark}] {content}"
                lines.append(f"  {row}" if color is None else f"  [{color}]{row}[/{color}]")
        else:
            lines.append("  [dim](none)[/dim]")
        lines += ["", f"[b][{p.secondary}]Active tools[/{p.secondary}][/b]"]
        if active_tools:
            lines += [f"  [dim]-[/dim] {n}" for n in active_tools]
        else:
            lines.append("  [dim](none)[/dim]")
        lines += ["", f"[b][{p.secondary}]Active plugins[/{p.secondary}][/b]"]
        if active_plugins:
            lines += [f"  [dim]-[/dim] {escape_markup(printable_ascii(n))}" for n in active_plugins]
        else:
            lines.append("  [dim](none)[/dim]")
        if lsp_servers:
            colors = {"running": p.secondary, "starting": p.primary, "crashed": p.error,
                      "failed": p.error, "missing": p.error}
            lines += ["", f"[b][{p.secondary}]LSP[/{p.secondary}][/b]"]
            for label, state in lsp_servers:
                clean_state = printable_ascii(str(state))
                color = colors.get(clean_state)
                shown = escape_markup(clean_state)
                badge = f"[{color}]{shown}[/{color}]" if color else f"[dim]{shown}[/dim]"
                lines.append(f"  [dim]-[/dim] {escape_markup(printable_ascii(str(label)))}  {badge}")
        text = "\n".join(lines)
        self.last_text = text
        self.update(text)


class WorkingIndicator(Static):
    """A one-line animated spinner shown above the chatbox while a turn is running.

    Hidden when idle. ``start()`` reveals it and animates the braille frames on a
    timer; ``stop()`` hides it and pauses the timer."""

    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__("", *args, **kwargs)
        self._i = 0
        self._label = "Agent working…"
        self._timer: "Timer | None" = None

    def on_mount(self) -> None:
        self.display = False  # idle by default

    def start(self, label: str = "Agent working…") -> None:
        self._label = label
        self.display = True
        if self._timer is None:
            self._timer = self.set_interval(0.1, self._tick)
        else:
            self._timer.resume()
        self._tick()

    def set_phase(self, label: str) -> None:
        """Update the spinner's label mid-turn (Thinking… / Using X… / Responding…)."""
        self._label = label
        if self.display:
            self._tick()

    def _bind_store(self, store: "UIStore") -> None:
        """Start/stop the spinner when the store's busy flag changes."""
        def _on_busy(_value: object) -> None:
            if store.busy:
                # Keep the label the caller started with: _drive shows "... Ctrl+S
                # to stop" and then posts BusyChanged; restarting with the default
                # label here hid the stop hint mid-turn (and with it the eval
                # driver's busy anchor, which then quit a live turn).
                self.start(self._label)
            else:
                self.stop()
        self.watch(store, "busy", _on_busy, init=False)

    def stop(self) -> None:
        self.display = False
        if self._timer is not None:
            self._timer.pause()

    def _tick(self) -> None:
        amber = active().primary

        self._i = (self._i + 1) % len(self.FRAMES)
        self.update(f"[{amber}]{self.FRAMES[self._i]}[/{amber}] [dim]{self._label}[/dim]")


_AT_TOKEN = re.compile(r'(?<!\S)@("[^"]*|[^\s"]*)$')


def at_token(before_cursor: str) -> str | None:
    """The partial ``@`` reference ending at the cursor, without the ``@``."""
    if before_cursor[:1] in ("/", "#"):
        return None
    m = _AT_TOKEN.search(before_cursor)
    return m.group(1) if m else None


def at_insert(path: str) -> str:
    """Text replacing the ``@token``. A folder stays open (no closing quote or
    space) so the picker keeps drilling down."""
    is_dir = path.endswith("/")
    if " " in path:
        return f'@"{path}' if is_dir else f'@"{path}" '
    return f"@{path}" if is_dir else f"@{path} "


_PASTE_TOKEN = re.compile(r'"([^"]+)"|\'((?:[^\']|\'\')+)\'|((?:\\.|\S)+)')
_POSIX_ESCAPE = re.compile(r"\\([^\w\\/])")  # "\ " "\(" "\'" but not "\U" in C:\Users
# VS Code formats a drop for its shell: PowerShell "& 'C:\a b.png'" (call
# operator, '' escapes '), Git Bash '/c/a b.png', WSL '/mnt/c/a b.png'.
_PS_CALL = re.compile(r"^&\s+(?=')")
_POSIX_DRIVE = re.compile(r"^/(?:mnt/)?([A-Za-z])(?:/|$)")


def paste_as_refs(text: str, root: Path, *, posix: bool = os.name != "nt") -> str | None:
    """What a terminal pastes when a file is dropped on it, as ``@`` references.
    ``None`` (insert the paste as is) unless every token is an existing path."""
    from urllib.parse import unquote, urlparse
    from urllib.request import url2pathname

    from ziro.fs.tools import is_network_path, links_to_network

    refs: list[str] = []
    text = text.strip()
    if not posix:
        text = _PS_CALL.sub("", text)
    for m in _PASTE_TOKEN.finditer(text):
        raw = m.group(1) or m.group(2) or m.group(3)
        if m.group(3) and posix:
            raw = _POSIX_ESCAPE.sub(r"\1", raw)
        if m.group(2) and not posix:
            raw = raw.replace("''", "'")  # PowerShell quoting
        if not posix and (d := _POSIX_DRIVE.match(raw)):
            raw = f"{d.group(1).upper()}:\\" + raw[d.end():].replace("/", "\\")
        if raw.startswith("file://"):
            url = urlparse(raw)
            if url.netloc not in ("", "localhost"):
                return None  # file://host/share is a network path
            raw = url2pathname(unquote(url.path))
        if is_network_path(raw):
            return None  # never stat it: that alone contacts the host
        p = Path(raw).expanduser()
        if not p.is_absolute() or links_to_network(p) or not p.exists() or '"' in raw:
            return None
        resolved, base = p.resolve(), root.resolve()
        shown = resolved.relative_to(base).as_posix() if resolved.is_relative_to(base) else raw
        refs.append(f'@"{shown}"' if " " in shown else f"@{shown}")
    return " ".join(refs) + " " if refs else None


class CommandSuggestions(Static):
    """An arrow-navigable, context-aware dropdown of slash-command suggestions.

    Two modes, driven by what the user has typed:

    - **command-name** (``/ag``) — match the registered command names (the same
      :class:`~ziro_cli.commands.registry.CommandRegistry` the REPL uses, so the surface
      never drifts).
    - **argument** (``/agent re``, ``/model anthropic``) — once a command name is
      complete and a space typed, match *argument values* from a per-command
      provider (e.g. the agent list, the OpenRouter model catalog).

    - **@**: when the text before the cursor ends in an ``@token``, rank project
      paths (see ``ziro_cli/tui/path_index.py``).

    Up/Down move the highlighted row; the app reads :attr:`selected_insert` to
    complete the input. Hidden when nothing matches."""

    #: Last text passed to ``update`` — exposed for tests/inspection.
    last_text: str = ""

    #: Rows shown at once. The full match list can be hundreds long (model catalog);
    #: it scrolls — a sliding window of this size follows the highlighted row.
    MAX_ROWS = 12

    def __init__(
        self,
        commands: "list[Command]",
        arg_providers: "dict[str, Any] | None" = None,
        paths_provider: "Callable[[], list[str]] | None" = None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        super().__init__("", *args, **kwargs)
        self._commands = commands
        self._arg_providers = arg_providers or {}
        self._paths_provider = paths_provider
        self.mode: Literal["", "cmd", "plugin", "at"] = ""
        self.at_token_len: int = 0
        # The FULL match list (not truncated). Each item is (display, insert).
        # `selected` ranges over all of it; `_win_start` is the top of the rendered
        # window. `matches` keeps the insert texts for the app + tests.
        self._items: list[tuple[str, str]] = []
        self.matches: list[str] = []
        self.selected: int = 0
        self._win_start: int = 0
        # True while the '#' (plugin) palette is showing — drives grouped
        # rendering (plugin-id headers) in ``_paint``.
        self._grouped: bool = False

    def on_mount(self) -> None:
        self.display = False

    def set_commands(self, commands: "list[Command]") -> None:
        """F26: rebind the command list (the boot shell starts with none until the
        engine attaches and registers them)."""
        self._commands = commands

    def update_for(self, value: str) -> list[str]:
        """Recompute suggestions for ``value``; reset the selection; toggle
        visibility. Returns the list of *insert* strings (also on ``self.matches``)."""
        items = self._compute(value)
        if not items:
            return self._hide()
        self._items = items
        self.matches = [insert for _disp, insert in items]
        self.selected = 0
        self._win_start = 0
        self.display = True
        self._paint()
        return self.matches

    def _compute(self, value: str) -> list[tuple[str, str]]:
        token = at_token(value)
        if token is not None and self._paths_provider is not None:
            self._grouped = False
            self.mode = "at"
            self.at_token_len = len(token) + 1
            from ziro_cli.tui.path_index import rank

            query = token.lstrip('"')
            return [(p, at_insert(p)) for p in rank(self._paths_provider(), query)]
        if not value or value[0] not in ("/", "#"):
            self._grouped = False
            self.mode = ""
            return []
        if value[0] == "#":
            self._grouped = True
            self.mode = "plugin"
            return self._compute_plugin(value[1:])
        self._grouped = False
        self.mode = "cmd"
        body = value[1:]
        if " " not in body:
            # command-name mode — CORE commands only ('/' never lists plugins).
            prefix = body.lower()
            out: list[tuple[str, str]] = []
            for cmd in self._commands:
                if cmd.source != "builtin":
                    continue
                if cmd.name.startswith(prefix):
                    usage = cmd.usage or f"/{cmd.name}"
                    out.append((f"{usage:<18} {cmd.help}", f"/{cmd.name} "))
            return out
        # argument mode: /<cmd> <prefix…> — unchanged (plugin commands have no
        # arg providers, so this stays core-only in practice).
        cmd_name, _, rest = body.partition(" ")
        provider = self._arg_providers.get(cmd_name.lower())
        if provider is None:
            return []  # free-form arg (/thread id, /save path) → no list
        needle = rest.strip().lower()
        results: list[tuple[str, str]] = []
        for item in provider():
            # A provider may return a plain value (display == inserted, e.g. models)
            # or a (display, value) pair — e.g. agents show the meta.yaml NAME but
            # insert the stable id. Match on either so typing the id still finds it.
            display, val = item if isinstance(item, tuple) else (item, item)
            if needle in display.lower() or needle in val.lower():
                results.append((display, f"/{cmd_name} {val}"))
        return results

    def _compute_plugin(self, body: str) -> list[tuple[str, str]]:
        """The '#' plugin palette: plugin commands only, ordered by plugin id
        then name so ``_paint`` can inject group headers. A row's display is the
        command part (after ':'); its insert is ``#<plugin>:<cmd> ``. Filter
        matches the plugin id OR the command part by prefix."""
        from ziro_cli.commands.registry import group_plugin_commands

        prefix = body.strip().lower()
        plugins = [c for c in self._commands if c.source == "plugin"]

        def _match(cmd: "Command") -> bool:
            if not prefix:
                return True
            short = cmd.name.split(":", 1)[1] if ":" in cmd.name else cmd.name
            return cmd.name.lower().startswith(prefix) or short.lower().startswith(prefix)

        matched = sorted((c for c in plugins if _match(c)), key=lambda c: c.name)
        items: list[tuple[str, str]] = []
        for _pid, cmds in group_plugin_commands(matched):
            for cmd in cmds:
                short = cmd.name.split(":", 1)[1] if ":" in cmd.name else cmd.name
                label = f"{short} {cmd.argument_hint}".rstrip()
                items.append((f"{label:<20} {cmd.help}", f"#{cmd.name} "))
        return items

    def move(self, delta: int) -> None:
        """Up/Down: move the highlight (clamped to the full list) and scroll the
        window so the selection stays visible."""
        if not self._items:
            return
        self.selected = max(0, min(self.selected + delta, len(self._items) - 1))
        self._paint()

    @property
    def selected_insert(self) -> str | None:
        if not self._items:
            return None
        return self._items[self.selected][1]

    @property
    def top(self) -> str | None:
        """Insert text of the highlighted row (back-compat alias)."""
        return self.selected_insert

    def _paint(self) -> None:
        total = len(self._items)
        grouped = self._grouped

        def _pid(n: int) -> str:
            # insert is "#<plugin>:<cmd> " in grouped mode.
            return self._items[n][1][1:].split(":", 1)[0]

        def _window_end(start: int) -> int:
            """The end index of the largest window from ``start`` whose RENDERED
            lines (command rows + injected group headers) fit ``MAX_ROWS``. Counting
            headers in the budget is the fix for the '#' palette overflowing its
            fixed-height box: without it, header lines pushed rows past the CSS
            max-height on a non-scrolling Static, so the lower rows + the '↓ N more'
            hint were clipped — reading as "no scroll". '/' mode has no headers, so
            this is byte-identical to the old row-count window there."""
            used = 0
            prev: str | None = None
            n = start
            while n < total:
                cost = 1
                if grouped:
                    pid = _pid(n)
                    if pid != prev:
                        cost += 1  # a group header line precedes this row
                    prev = pid
                if used + cost > self.MAX_ROWS and n > start:
                    break
                used += cost
                n += 1
            return max(n, start + 1)  # always show at least the selected row

        # Slide the window so `selected` stays visible within the line budget.
        if self.selected < self._win_start:
            self._win_start = self.selected
        end = _window_end(self._win_start)
        while self.selected >= end:
            self._win_start += 1
            end = _window_end(self._win_start)

        p = active()

        lines: list[str] = []
        if self._win_start > 0:
            lines.append(f"[dim]  ↑ {self._win_start} more[/dim]")
        prev_pid: str | None = None
        for n in range(self._win_start, end):
            disp, insert = self._items[n]
            if grouped:
                pid = insert[1:].split(":", 1)[0]
                if pid != prev_pid:
                    lines.append(f"[dim]{escape_markup(printable_ascii(pid))}[/dim]")
                    prev_pid = pid
                # plugin-controlled (hint, help): escaped at paint so prefix matching sees raw text
                disp = escape_markup(printable_ascii(disp))
            if n == self.selected:
                lines.append(f"[reverse {p.primary}]› {disp}[/reverse {p.primary}]")
            else:
                lines.append(f"[{p.secondary}]  {disp}[/{p.secondary}]")
        if end < total:
            lines.append(f"[dim]  ↓ {total - end} more[/dim]")
        text = "\n".join(lines)
        self.last_text = text
        self.update(text)

    def _hide(self) -> list[str]:
        self._items = []
        self.matches = []
        self.selected = 0
        self._win_start = 0
        self._grouped = False
        self.mode = ""
        self.at_token_len = 0
        self.last_text = ""
        self.display = False
        return []


class StatusFooter(Static):
    """``agent · thread · model · think``. Token usage is NOT shown here — the
    top-right context badge in the header is the single source for it."""

    #: Last text passed to ``update`` — exposed for tests/inspection.
    last_text: str = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._session_line: str = ""
        # The footer renders two independent concerns into one line: the startup
        # indicator (prefix) and the session identity. They are kept as state and
        # re-composed on every change so a startup tick never wipes the identity.
        self._startup: dict | None = None
        # F45: the "N requests (ctrl+r)" badge shown while the user is typing.
        self._request_badge: str = ""

    def _bind_store(self, store: "UIStore") -> None:
        """Repaint session identity from the store."""
        def _session(_v: object = None) -> None:
            self.set_session(
                agent=store.agent_name or "-",
                thread=store.thread or "-",
                model=store.model or "-",
                effort=store.effort or "default",
                provider=store.provider or None,
                mode_badge=store.mode_badge,
                mode_color=store.mode_color,
            )
        for field in ("agent_name", "thread", "model", "effort", "provider",
                      "mode", "mode_badge", "mode_color"):
            self.watch(store, field, _session, init=False)
        self.watch(
            store, "startup",
            lambda _v: self.set_startup(store.startup),
            init=False,
        )
        # Re-render with the new palette when the theme changes (set_session /
        # set_startup bake active() colors into markup on every call).
        self.watch(store, "theme", _session, init=False)

    def _set(self, text: str) -> None:
        self.last_text = text
        self.update(text)

    def set_session(self, *, agent: str, thread: str, model: str,
                    effort: str | None = None, provider: str | None = None,
                    mode_badge: str = "", mode_color: str | None = None) -> None:
        # Escape EVERY '[' in data (thread title / agent / model / …) — see
        # ``escape_markup``: rich/textual escape helpers under-escape a lone '[Context:'
        # and Textual's visualize parser then crashes the footer.
        eff = f"  |  think: {escape_markup(effort or 'default')}"
        prov = f" ({escape_markup(provider)})" if provider else ""
        th = f"thread: {escape_markup(thread)}  |  " if get_show_thread_in_footer() else ""
        # Task 8: the mode badge (e.g. "[PLAN]"), left of "agent:". mode_color is a
        # theme-SLOT name (resolved fresh from active() so it follows a theme
        # switch); hidden entirely (a plain passthrough mode) when either is empty.
        badge = ""
        if mode_badge and mode_color:
            color = getattr(active(), mode_color, None)
            if color:
                badge = f"[{color}]\\[{escape_markup(mode_badge)}][/{color}]  "
        self._session_line = (
            f"{badge}agent: {escape_markup(agent)}  |  {th}"
            f"model: {escape_markup(model)}{prov}{eff}"
        )
        self._recompose()

    def set_startup(self, status: dict | None) -> None:
        """F25: show a ``● warming model · MCP 3/5 connected · 1 failed…`` indicator
        while background startup work is in flight; cleared once ``ready`` (or no
        status). Honest progress — never implies wrong data."""
        self._startup = status
        self._recompose()

    def set_request_badge(self, text: str) -> None:
        """F45: show or clear the ``N requests (ctrl+r)`` badge while the user is typing."""
        self._request_badge = text
        self._recompose()

    def _startup_prefix(self) -> str | None:
        """The ``● warming model · MCP 3/5 connected · 1 failed…`` indicator, or None
        when startup has settled / no status is set."""
        status = self._startup
        if not status or status.get("ready"):
            return None
        parts: list[str] = []
        # F26: the engine (graph) is still building → "starting"; once built but the
        # model is still warming → "warming model" (build_ready defaults True so F25
        # callers that omit the key are unchanged).
        if not status.get("build_ready", True):
            parts.append("starting")
        elif not status.get("model_ready"):
            parts.append("warming model")
        if status.get("mcp_total") and not status.get("mcp_done"):
            seg = (f"MCP {status.get('mcp_connected', 0)}/"
                   f"{status.get('mcp_total', 0)} connected")
            if status.get("mcp_error"):
                seg += f" · {status.get('mcp_error')} failed"
            parts.append(seg)
        if not parts:
            return None
        amber = active().primary
        return f"[{amber}]● {' · '.join(parts)}…[/{amber}]"

    def _recompose(self) -> None:
        """Compose the two concerns — startup prefix + session line — into one line.
        Each is independent state, so a startup tick never clobbers the identity."""
        line = self._session_line
        if self._request_badge:
            color = active().primary
            line = f"[{color}]\\[{escape_markup(self._request_badge)}][/{color}]  {line}"
        prefix = self._startup_prefix()
        if prefix:
            line = f"{prefix}  [dim]|[/dim]  {line}"
        self._set(line)


def read_total_tokens(values: dict) -> int | None:
    """Extract the total-token count from a stream ``values`` payload, tolerant of
    the ``usage`` / ``token_usage`` / ``usage_metadata`` shapes. Single source of the
    numerator for the footer (absolute) and the ContextBadge (% of budget). Returns
    ``None`` when no numeric total is present (e.g. a k=v-only usage dict), so the
    meter stays hidden — fail-safe (F16)."""
    if not isinstance(values, dict):
        return None
    for key in ("usage", "token_usage", "usage_metadata"):
        u = values.get(key)
        if isinstance(u, dict):
            total = u.get("total_tokens") or u.get("total")
            if total is not None:
                return int(total)
        if isinstance(u, int):
            return u
    total = values.get("total_tokens")
    if total is not None:
        return int(total)
    # The graph state carries no top-level usage channel — the real figure rides on
    # the last AIMessage's ``usage_metadata`` (LangChain) or ``response_metadata``
    # token usage. Scan messages newest-first so the meter/footer track live usage.
    return _tokens_from_messages(values.get("messages"))


def _tokens_from_messages(messages: object) -> int | None:
    """Pull the most recent per-call token total off the message list.

    ``input_tokens`` is the size of the request the model just saw — the right
    numerator for "context used". Falls back to ``total_tokens``/``total`` when an
    input figure is absent. Tolerant of message objects (attrs) and plain dicts."""
    if not isinstance(messages, list):
        return None

    def _usage(m: object) -> dict | None:
        um = getattr(m, "usage_metadata", None)
        if um is None and isinstance(m, dict):
            um = m.get("usage_metadata")
        if isinstance(um, dict) and um:
            return um
        rm = getattr(m, "response_metadata", None)
        if rm is None and isinstance(m, dict):
            rm = m.get("response_metadata")
        if isinstance(rm, dict):
            tu = rm.get("token_usage") or rm.get("usage")
            if isinstance(tu, dict) and tu:
                return tu
        return None

    for m in reversed(messages):
        u = _usage(m)
        if not u:
            continue
        val = (
            u.get("input_tokens")
            or u.get("prompt_tokens")
            or u.get("total_tokens")
            or u.get("total")
        )
        if val is not None:
            return int(val)
    return None


def _fmt_tokens(n: int) -> str:
    """Compact token count: 25000 → '25K', 1_200_000 → '1.2M', 900 → '900'."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{round(n / 1_000)}K"
    return str(n)


class ContextBadge(Static):
    """Top-right context indicator: ``<used> / <budget>`` always visible once usage
    is known; the hover tooltip carries the full gauge (bar + pct + compaction line).
    Single source for context usage — replaces the old bottom ContextMeter. Read-only:
    it paints a count the stream already produced against the same budget math
    (``window.py``) the compaction layer owns."""

    WIDTH = 20  # gauge bar width, in cells (tooltip only)
    last_text: str = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._cfg: "CompactionConfig | None" = None
        self._model: str | None = None
        self._provider: str | None = None

    def on_mount(self) -> None:
        self.display = False  # nothing until usage is known

    def _bind_store(self, store: "UIStore") -> None:
        self.watch(store, "used_tokens",
                   lambda _v: self.update_usage(store.used_tokens), init=False)

    def configure(self, *, model: str | None, cfg: "CompactionConfig",
                  provider: str | None = None) -> None:
        self._model, self._cfg, self._provider = model, cfg, provider

    def update_usage(self, used_tokens: int | None) -> None:
        from ziro.compaction.window import resolve_budget_gauge

        if used_tokens is None or self._cfg is None:
            self.display = False
            return
        g = resolve_budget_gauge(used_tokens, self._model, self._cfg, self._provider)
        self.display = True
        count = f"[dim]{_fmt_tokens(g.used)} / {_fmt_tokens(g.usable)}[/dim]"
        self.last_text = count
        self.update(count)
        self.tooltip = self._gauge_text(g)

    def _gauge_text(self, g: "BudgetGauge") -> str:
        ratio = g.used_pct
        filled = min(self.WIDTH, round(ratio * self.WIDTH))
        trip = min(self.WIDTH - 1, round(g.trigger_pct * self.WIDTH))
        bar = "".join("|" if i == trip else ("#" if i < filled else "-")
                      for i in range(self.WIDTH))
        return (f"Context {round(ratio * 100)}%\n{bar}\n"
                f"compaction at {round(g.trigger_pct * 100)}%")
