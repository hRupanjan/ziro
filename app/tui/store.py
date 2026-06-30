"""Central reactive state store for the TUI (the single source of truth).

A non-visual ``Static`` (display:none) so Textual ``reactive`` descriptors and
cross-widget ``self.watch(store, "field", cb)`` subscriptions work. Mutated ONLY by
the App's ``on_<Message>`` handlers (see app/tui/messages.py); never by widgets.
Render widgets subscribe to the fields they paint and repaint in their watchers.
"""
from __future__ import annotations

from textual.reactive import reactive
from textual.widgets import Static


class UIStore(Static):
    # session identity
    agent_name: reactive[str] = reactive("")
    agent_id: reactive[str] = reactive("")
    model: reactive[str] = reactive("")
    thread: reactive[str] = reactive("")
    effort: reactive[str] = reactive("")
    # lifecycle
    busy: reactive[bool] = reactive(False)
    turn_active: reactive[bool] = reactive(False)
    build_ready: reactive[bool] = reactive(False)
    startup: reactive[dict] = reactive(dict)
    # content
    todos: reactive[list] = reactive(list)
    active_tools: reactive[list] = reactive(list)
    used_tokens: reactive[int | None] = reactive(None)
    # chrome
    theme: reactive[str] = reactive("carbon")

    def on_mount(self) -> None:
        self.display = False
