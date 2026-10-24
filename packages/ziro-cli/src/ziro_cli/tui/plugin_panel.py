"""The Plugin Control Panel for the Ziro TUI (Track J).

A :class:`textual.screen.ModalScreen` that renders the discovered plugins
(:func:`ziro.plugins.discovery.get_registry`) in a scrollable table and lets the
user enable / disable one inline **for the current thread**. The panel itself is
state-agnostic — it renders on/off via an injected ``is_active`` callable (the
app wires this to the thread-effective state, not a plugin's global ``enabled``
flag) — and a toggle applies via the app-provided ``apply`` callable, which
writes a thread override and reconciles MCP + prompt-macro surfacing, so
changes take effect without a restart.

Mirrors the F17 :class:`~ziro_cli.tui.mcp_panel.McpPanel`: mutations run in a Textual
worker (never the UI thread) and are marshalled onto the graph loop through a
``submit`` callable handed in by the app. ``apply`` (also app-provided) performs
the persist + hot-load; the panel only drives the table and refreshes it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from rich.markup import escape
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Static

from ziro.plugins.text import printable_ascii

from ziro_cli.tui.theme import active
from ziro_cli.tui.widgets import escape_markup

if TYPE_CHECKING:
    from ziro.plugins.models import Plugin
    from ziro.plugins.user_config import UserConfigOption

Submit = Callable[[Coroutine[Any, Any, Any]], Awaitable[Any]]
# apply(plugin_id, enabled) -> persists the flag + runs the live hot-load.
Apply = Callable[[str, bool], Coroutine[Any, Any, None]]

_DANGEROUS = frozenset({"shell_exec", "process_spawn", "permission_widen"})


def _discovered_plugins() -> list["Plugin"]:
    from ziro.plugins import discovery

    return list(discovery.get_registry().plugins())


class PluginPanel(ModalScreen[None]):
    """Render + toggle discovered plugins. Dismisses with ``None`` (view-only)."""

    BINDINGS = [
        ("escape", "dismiss", "Close"),
        ("e", "act(True)", "Enable"),
        ("d", "act(False)", "Disable"),
        ("space", "toggle_plugin", "Toggle"),
        ("a", "toggle_auto_update", "Auto-update"),
        ("enter", "peek", "Info"),
        ("c", "configure", "Configure"),
        ("f", "refresh", "Refresh"),
    ]

    def __init__(self, apply: Apply, submit: Submit,
                 is_active: Callable[[str], bool] | None = None,
                 on_configured: Callable[[], None] | None = None) -> None:
        super().__init__()
        self._apply = apply
        self._submit = submit
        self._is_active = is_active or (lambda pid: True)
        # Called after the config modal saved a plugin's options (the app
        # re-surfaces MCP servers and prompt macros on it).
        self._on_configured = on_configured
        self._busy: set[str] = set()  # plugin ids with an in-flight toggle

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="plugin-panel"):
            yield Static("Plugins", id="plugin-title", classes="modal-title")
            table: DataTable = DataTable(id="plugin-table", cursor_type="row")
            table.add_columns("plugin", "state", "components", "grants", "trust")
            yield table
            yield Static("", id="plugin-detail")
            yield Static(
                "↑↓  select      E enable · D disable · Space toggle · A auto-update · "
                "Enter info · C configure      F refresh · Esc close",
                classes="modal-hint",
            )
            with Horizontal(id="plugin-actions"):
                # No "Info" button: it overflowed the row (5 buttons wider than the
                # panel → the row wrapped into a tall empty box). Info is reachable via
                # Enter or clicking a row (both call action_peek).
                yield Button("Enable", id="plugin-enable", variant="primary")
                yield Button("Disable", id="plugin-disable")
                yield Button("Refresh", id="plugin-refresh")
                yield Button("Close", id="plugin-close")

    def on_mount(self) -> None:
        self._render_table()
        self.query_one("#plugin-table", DataTable).focus()

    # ---- rendering -------------------------------------------------------

    def _render_table(self) -> None:
        table = self.query_one("#plugin-table", DataTable)
        cursor = table.cursor_coordinate
        table.clear()
        for p in _discovered_plugins():
            table.add_row(*self._row_cells(p), key=p.id)
        if table.row_count:
            try:
                table.cursor_coordinate = cursor
            except Exception:  # noqa: BLE001 — out of range after a change
                pass
        self._render_detail()

    def _row_cells(self, p: "Plugin") -> tuple[str, str, str, str, str]:
        pal = active()
        busy = p.id in self._busy
        if busy:
            state = f"[{pal.primary}]◐ …[/{pal.primary}]"
        elif self._is_active(p.id):
            state = f"[{pal.secondary}]● on[/{pal.secondary}]"
        else:
            state = f"[{pal.muted}]○ off[/{pal.muted}]"

        counts: dict[str, int] = {}
        grants: set[str] = set()
        for c in p.components:
            counts[c.kind] = counts.get(c.kind, 0) + 1
            grants.update(g.kind for g in c.grants)
        abbr = {"skill": "sk", "agent": "ag", "command": "cmd", "hook": "hk", "mcp_server": "mcp",
                "lsp_server": "lsp", "output_style": "sty", "monitor": "mon", "theme": "thm", "workflow": "wf"}
        comp = " ".join(f"{abbr.get(k, k)}{v}" for k, v in sorted(counts.items())) or "-"

        dangerous = grants & _DANGEROUS
        grant_cell = f"[{pal.error}]! {' '.join(sorted(dangerous))}[/{pal.error}]" if dangerous else "-"
        trust_cell = self._trust_cell(p, bool(dangerous))
        label = f"{p.id} ({p.display_name})" if p.display_name and p.display_name != p.name else p.id
        return (escape(printable_ascii(label)), state, comp, grant_cell, trust_cell)

    def _trust_cell(self, p: "Plugin", dangerous: bool) -> str:
        pal = active()
        if self._ledger_entry(p.id).get("pending_trust"):
            return f"[{pal.error}]update pending trust[/{pal.error}]"
        if not dangerous:
            return "[dim]-[/dim]"
        from ziro.core import trust
        from ziro.plugins import discovery

        base = discovery._plugin_dir(p)
        trusted = base is not None and trust.is_plugin_trusted(p.id, base, p.trust_entry)
        return (f"[{pal.secondary}]trusted[/{pal.secondary}]" if trusted
                else f"[{pal.error}]UNTRUSTED[/{pal.error}]")

    def _selected(self) -> str | None:
        table = self.query_one("#plugin-table", DataTable)
        if table.row_count == 0:
            return None
        key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
        return str(key.value) if key and key.value is not None else None

    def _plugin(self, plugin_id: str) -> "Plugin | None":
        return next((p for p in _discovered_plugins() if p.id == plugin_id), None)

    def _render_detail(self) -> None:
        detail = self.query_one("#plugin-detail", Static)
        pid = self._selected()
        p = self._plugin(pid) if pid else None
        if p is None:
            detail.update("")
            return
        ver = f" v{p.version}" if p.version else ""
        extra = f": {p.description}" if p.description else ""
        text = f"{p.id}{ver}{extra}"
        market = self._market(p.id)
        if market:
            from ziro.plugins import marketplace

            text += f"  auto-update: {'on' if marketplace.auto_update_enabled(market) else 'off'} ({market})"
        detail.update(f"[dim]{escape_markup(printable_ascii(text))}[/dim]")

    @staticmethod
    def _ledger_entry(plugin_id: str) -> dict:
        from ziro.plugins import installer

        try:
            entry = installer.list_installed().get(plugin_id)
        except Exception:  # noqa: BLE001 — a display must never take the panel down
            return {}
        return entry if isinstance(entry, dict) else {}

    def _market(self, plugin_id: str) -> str:
        """The marketplace a ledger install came from ('' for any other plugin)."""
        market = self._ledger_entry(plugin_id).get("marketplace")
        return market if isinstance(market, str) else ""

    # ---- actions ---------------------------------------------------------

    def action_refresh(self) -> None:
        self._render_table()

    def action_toggle_plugin(self) -> None:
        pid = self._selected()
        p = self._plugin(pid) if pid else None
        if p is not None:
            self.action_act(not self._is_active(p.id))

    def action_toggle_auto_update(self) -> None:
        """A: flip the auto-update of the selected plugin's marketplace (the policy is
        checked; a plugin without a marketplace has nothing to toggle)."""
        from ziro.plugins import marketplace

        pid = self._selected()
        market = self._market(pid) if pid else ""
        if not market:
            return
        if marketplace.set_auto_update(market, not marketplace.auto_update_enabled(market)):
            self._render_detail()
            return
        reason = marketplace.check_marketplace(market) or "auto-update could not be changed"
        self.query_one("#plugin-detail", Static).update(
            f"[{active().error}]{escape_markup(printable_ascii(reason))}[/{active().error}]")

    def action_act(self, enable: bool) -> None:
        pid = self._selected()
        p = self._plugin(pid) if pid else None
        if p is None or pid in self._busy or self._is_active(p.id) == enable:
            return
        self._busy.add(p.id)
        self._render_table()  # show the spinner immediately
        self._run_toggle(p.id, enable)

    @work(exclusive=False)
    async def _run_toggle(self, plugin_id: str, enable: bool) -> None:
        try:
            await self._submit(self._apply(plugin_id, enable))
        except Exception as exc:  # noqa: BLE001 — never wedge the panel
            self.app.bell()
            self.query_one("#plugin-detail", Static).update(
                f"[{active().error}]toggle failed:[/{active().error}] "
                f"{escape_markup(printable_ascii(str(exc)))}")
        else:
            if enable:
                self._maybe_open_config(plugin_id)
        finally:
            self._busy.discard(plugin_id)
            self._render_table()

    def action_configure(self) -> None:
        """C: open the config modal for the selected plugin."""
        pid = self._selected()
        p = self._plugin(pid) if pid else None
        if p is not None:
            self._open_config(p)

    def _maybe_open_config(self, plugin_id: str) -> None:
        """After a successful enable: open the config modal when the plugin still
        needs its options (a required option has no value yet)."""
        from ziro.plugins import user_config as uc

        p = self._plugin(plugin_id)
        if p is None:
            return
        try:
            if not uc.needs_prompt(p):
                return
        except Exception:  # noqa: BLE001 — configuring is optional, never wedge the panel
            return
        self._open_config(p)

    def _open_config(self, p: "Plugin") -> None:
        """Push the config modal for ``p``; the app re-surfaces the plugin when
        the modal saved something."""
        def _done(ok: bool | None) -> None:
            if ok and self._on_configured is not None:
                self._on_configured()

        self.app.push_screen(PluginConfigModal(p), callback=_done)

    def action_peek(self) -> None:
        pid = self._selected()
        p = self._plugin(pid) if pid else None
        if p is not None:
            self.app.push_screen(PluginInfoModal(p))

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self._render_detail()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        self.action_peek()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "plugin-close":
            self.dismiss(None)
        elif bid == "plugin-refresh":
            self._render_table()
        elif bid == "plugin-enable":
            self.action_act(True)
        elif bid == "plugin-disable":
            self.action_act(False)


class PluginInfoModal(ModalScreen[None]):
    """Scrollable consent manifest + component list for one plugin."""

    BINDINGS = [("escape", "dismiss", "Back"), ("enter", "dismiss", "Back")]

    def __init__(self, plugin: "Plugin") -> None:
        super().__init__()
        self._plugin = plugin

    def compose(self) -> ComposeResult:
        import dataclasses

        from ziro.plugins import discovery
        from ziro.plugins.consent import build_consent_manifest, render_consent_manifest
        from ziro.plugins.user_config import blocked_components
        from ziro_cli.cli.plugin import describe_options_lines

        p = self._plugin
        m = build_consent_manifest(p)
        m = dataclasses.replace(m, notes=[*m.notes, *discovery.plugin_runtime_notes(p)])
        manifest = escape_markup(render_consent_manifest(m))
        options = describe_options_lines(p)
        extra = [*(["Config:", *(f"  {o}" for o in options)] if options else []), *blocked_components(p)]
        with Vertical(id="plugin-info"):
            yield Static(escape_markup(printable_ascii(p.id)), id="plugin-info-title", classes="modal-title")
            with VerticalScroll(id="plugin-info-list"):
                yield Static(manifest, classes="tool-entry")
                for line in extra:
                    yield Static(printable_ascii(line), classes="tool-entry", markup=False)
                for c in p.components:
                    grants = " ".join(g.kind for g in c.grants)
                    tail = f"  [dim]! {grants}[/dim]" if grants else ""
                    name = escape_markup(printable_ascii(c.name))
                    yield Static(f"[dim]{c.kind}[/dim]  {name}{tail}", classes="tool-entry")
            yield Static("↑↓ · PgUp/PgDn  scroll      Esc  back", classes="modal-hint")
            with Horizontal(classes="modal-actions"):
                yield Button("Back", id="plugin-info-close", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)


class PluginConfigModal(ModalScreen[bool]):
    """One input per plugin option: the TUI's half of the ``userConfig`` prompt.

    Dismisses with ``True`` when every value was written, ``False`` on cancel.
    A sensitive option is password-masked and never echoed: the modal only says
    ``set`` / ``not set`` for it, and the value itself reaches the OS credential
    store through the engine's store (never this file, never the transcript).

    The save runs in a worker and the writes happen off the UI thread, so a slow
    (or locked) credential store never freezes the TUI.
    """

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, plugin: "Plugin") -> None:
        super().__init__()
        self._plugin = plugin

    # ---- layout ----------------------------------------------------------

    def _schema(self) -> dict[str, "UserConfigOption"]:
        return getattr(self._plugin, "user_config_schema", None) or {}

    def _label(self, key: str, opt: "UserConfigOption") -> str:
        title = printable_ascii(opt.title).strip() or key
        return f"{title} ({key})" + (" *" if opt.required else "")

    def _placeholder(self, key: str, opt: "UserConfigOption", current: dict[str, str]) -> str:
        """The field's hint. A sensitive option never shows its value (nor its
        default): only whether one is held."""
        from ziro.plugins import user_config as uc

        parts: list[str] = []
        if opt.description:
            parts.append(printable_ascii(opt.description))
        if opt.options:
            parts.append("options: " + ", ".join(printable_ascii(o) for o in opt.options))
        if opt.sensitive:
            have = current.get(key)
            # a manifest default is in use, but the user stored nothing (same wording as the CLI prompt)
            parts.append("not set" if not have else "default" if opt.default is not None and have == uc.render(opt.default) else "set")
        elif opt.default is not None:
            parts.append("default: " + printable_ascii(uc.render(opt.default)))
        return escape_markup(" · ".join(parts))

    def compose(self) -> ComposeResult:
        p = self._plugin
        current, read_error = self._read_values()
        title = p.display_name or p.id
        with Vertical(id="plugin-config"):
            yield Static(
                escape_markup(printable_ascii(f"Configure {title}")),
                id="plugin-config-title", classes="modal-title",
            )
            with VerticalScroll(id="plugin-config-list"):
                for key, opt in self._schema().items():
                    yield Static(
                        escape_markup(printable_ascii(self._label(key, opt))),
                        classes="ucfg-label",
                    )
                    yield Input(
                        # A sensitive value is never prefilled (and never shown).
                        value="" if opt.sensitive else current.get(key, ""),
                        placeholder=self._placeholder(key, opt, current),
                        password=opt.sensitive,
                        id=f"ucfg-{key}",
                    )
            error_line = Static(escape_markup(printable_ascii(read_error)), id="ucfg-error")
            if read_error:
                error_line.styles.height = "auto"  # the line is empty (no room) until there is one
            yield error_line
            with Horizontal(classes="modal-actions"):
                yield Button("Save", id="ucfg-save", variant="primary")
                yield Button("Cancel", id="ucfg-cancel")

    # ---- reading ----------------------------------------------------------

    def _read_values(self) -> tuple[dict[str, str], str]:
        """The stored values for display and the error line.

        An unreadable ``plugins/config.json`` (a directory, EACCES) must never crash
        the modal - and never the Textual app around it: there are no values to show
        and the error is said instead."""
        from ziro.plugins import user_config as uc
        from ziro_cli.cli.plugin import OPTIONS_UNREADABLE

        try:
            return uc.peek_values(self._plugin), ""
        except uc.UserConfigError:
            return {}, OPTIONS_UNREADABLE
        except Exception:  # noqa: BLE001 - a display must never take the app down
            return {}, OPTIONS_UNREADABLE

    # ---- saving ----------------------------------------------------------

    def _collect(self) -> dict[str, str]:
        values: dict[str, str] = {}
        for key in self._schema():
            try:
                field = self.query_one(f"#ucfg-{key}", Input)
            except Exception:  # noqa: BLE001 — a field that is not there is simply unset
                continue
            values[key] = field.value
        return values

    def _persist(self, values: dict[str, str]) -> list[str]:
        """Write the typed values through the engine's store. Returns the errors
        (never a value: a rejected value is not echoed)."""
        from ziro.plugins import user_config as uc

        errors: list[str] = []
        current, read_error = self._read_values()
        if read_error:
            errors.append(read_error)  # the store could not be read: nothing below can succeed
        for key, opt in self._schema().items():
            raw = (values.get(key) or "").strip()
            if not raw:
                if opt.required and not current.get(key) and not read_error:
                    errors.append(f"{key} is required")
                continue
            if not opt.sensitive and raw == current.get(key, ""):
                continue  # unchanged: nothing to write
            try:
                uc.set_value(self._plugin.id, key, raw)
            except uc.UserConfigError as exc:
                msg = printable_ascii(str(exc))
                errors.append(msg if msg.startswith(f"{key}:") else f"{key}: {msg}")
            except Exception as exc:  # noqa: BLE001 — a bad value must not wedge the modal
                errors.append(f"{key}: {type(exc).__name__}")
        try:
            uc.mark_configured(self._plugin.id)
        except Exception:  # noqa: BLE001 — the values are written; the marker is optional
            pass
        return errors

    @work(exclusive=True)
    async def _save(self) -> None:
        errors = await asyncio.to_thread(self._persist, self._collect())
        if errors:
            error = self.query_one("#ucfg-error", Static)
            error.styles.height = "auto"  # the line is empty (no room) until there is one
            error.update(escape_markup(printable_ascii("; ".join(errors))))
            return
        self.dismiss(True)

    # ---- events ----------------------------------------------------------

    def action_cancel(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "ucfg-save":
            self._save()
        elif bid == "ucfg-cancel":
            self.dismiss(False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._save()
