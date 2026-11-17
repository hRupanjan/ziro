"""F58: the read-only session queue panel above the chat input.

It shows what is waiting behind the running turn (up to ``MAX_ROWS`` items and
a ``+N more`` line) and hides itself when the queue is empty, so an idle chat is
unchanged and the committed UI snapshots stay byte-identical.

Every ``SessionQueue.on_change`` caller runs on the thread that changed the
queue, and every mutation of the session queue happens on the UI thread
(``take``/``drop`` fire no callback at all), so the app's subscriber may refresh
this widget directly - no ``call_from_thread`` marshal is needed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from rich.text import Text
from textual.widgets import Static

from ziro_cli.commands.queue_cmds import format_items
from ziro_cli.tui.theme import active

if TYPE_CHECKING:
    from ziro.queue.session import SessionQueue

#: Rows shown before the "+N more" line.
MAX_ROWS = 3


class QueuePanel(Static):
    """The waiting session-queue items in one read-only block, or nothing."""

    def __init__(self, queue: "SessionQueue", *, id: str | None = None) -> None:
        super().__init__("", id=id)
        self._queue = queue
        #: Plain text of the last paint: exposed for tests, like the other widgets.
        self.last_text = ""
        self.display = False

    def on_mount(self) -> None:
        self.refresh_queue()

    def refresh_queue(self) -> None:
        """Repaint from the queue; hide the panel when nothing is waiting."""
        items = self._queue.items()
        if not items:
            self.last_text = ""
            self.update("")
            self.display = False
            return
        rows = format_items(items[:MAX_ROWS])
        hidden = len(items) - MAX_ROWS
        if hidden > 0:
            rows.append(f"+{hidden} more")
        self.last_text = "\n".join(rows)
        self.update(Text(self.last_text, style=active().muted))
        self.display = True
