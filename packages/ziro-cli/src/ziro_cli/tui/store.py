"""Central reactive state store for the TUI (the single source of truth).

A non-visual ``Static`` (display:none) so Textual ``reactive`` descriptors and
cross-widget ``self.watch(store, "field", cb)`` subscriptions work. Mutated ONLY by
the App's ``on_<Message>`` handlers (see ziro_cli/tui/messages.py); never by widgets.
Render widgets subscribe to the fields they paint and repaint in their watchers.
"""
from __future__ import annotations

from textual.reactive import reactive
from textual.widgets import Static


class UIStore(Static):
    # ---- WATCHED fields (drive UI via widget self.watch subscriptions) ----
    # session identity
    agent_name: reactive[str] = reactive("")
    agent_id: reactive[str] = reactive("")
    flavour: reactive[str] = reactive("")
    model: reactive[str] = reactive("")
    provider: reactive[str] = reactive("")
    # always_update: StatusFooter's thread segment is gated by a pref read fresh
    # on every set_session (get_show_thread_in_footer), not by this field's value
    # — a same-thread _refresh_footer() (e.g. the /settings footer-toggle row)
    # must still re-fire the watcher so the segment repaints. Only StatusFooter
    # watches "thread", so this is footer-local, not a broader repaint-storm risk.
    thread: reactive[str] = reactive("", always_update=True)
    effort: reactive[str] = reactive("")
    # Task 8: the active execution mode (Shift+Tab cycle) + footer badge, resolved
    # by the App from runner.mode / runner.modes_config. mode_color is a THEME SLOT
    # name (e.g. "secondary"), not a hex — so a theme switch re-resolves it live.
    # mode_badge=="" (or mode_color is None) ⇒ StatusFooter hides the badge.
    mode: reactive[str] = reactive("normal")
    mode_badge: reactive[str] = reactive("")
    mode_color: reactive[str | None] = reactive(None)
    # lifecycle — busy drives WorkingIndicator; startup drives StatusFooter.set_startup
    busy: reactive[bool] = reactive(False)
    startup: reactive[dict] = reactive(dict)
    # content — todos/active_tools drive SidePane; used_tokens drives footer+ContextBadge
    todos: reactive[list] = reactive(list)
    active_tools: reactive[list] = reactive(list)
    active_plugins: reactive[list] = reactive(list)  # plugins active in this thread → SidePane
    lsp_servers: reactive[list] = reactive(list)  # (label, state) of plugin LSP servers → SidePane
    used_tokens: reactive[int | None] = reactive(None)
    # chrome — theme drives HeaderBar/SidePane/StatusFooter repaint in new palette
    theme: reactive[str] = reactive("ziro")

    # ---- MIRROR / INSPECTION-ONLY fields (written but not currently watched) ----
    # These mirror App-level booleans (_build_ready, _turn_active) for external
    # inspection (e.g. tests, future widgets). No widget subscribes to them; the App's
    # own instance attributes remain the authority for internal control-flow.
    turn_active: reactive[bool] = reactive(False)
    build_ready: reactive[bool] = reactive(False)

    def on_mount(self) -> None:
        self.display = False
