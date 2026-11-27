"""F58: the read-only session queue panel above the chat input.

It shows what is waiting behind the running turn (up to ``MAX_ROWS`` items and
a ``+N more`` line) and hides itself when the queue is empty, so an idle chat is
unchanged and the committed UI snapshots stay byte-identical.

With ``queue_policy deliver_when: all_idle`` the panel also carries the status
line of a held queue (``queued: <n>, waiting for <k> subagent(s)``), so the user
can see why a typed line is not running yet.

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
        #: F58 Task 8: whether typed lines wait for the children, and how many are
        #: still working. The app recomputes both before every repaint.
        self._hold = False
        self._waiting_for = 0

    def on_mount(self) -> None:
        self.refresh_queue()

    def set_hold(self, hold: bool, waiting_for: int) -> None:
        """Tell the panel the ``deliver_when`` hold state (why a line is waiting)."""
        self._hold = hold
        self._waiting_for = waiting_for

    def hold_status(self) -> str:
        """The status line while typed lines wait for the children, else ``""``."""
        if not self._hold:
            return ""
        return (
            f"queued: {self._queue.count('message')}, "
            f"waiting for {self._waiting_for} subagent(s)"
        )

    def refresh_queue(self) -> None:
        """Repaint from the queue; hide the panel when nothing is waiting."""
        items = self._queue.items()
        status = self.hold_status()
        if not items:
            self._paint("")
            return
        rows = format_items(items[:MAX_ROWS])
        hidden = len(items) - MAX_ROWS
        if hidden > 0:
            rows.append(f"+{hidden} more")
        if status:
            rows.insert(0, status)
        self._paint("\n".join(rows))

    def _paint(self, text: str) -> None:
        self.last_text = text
        self.update(Text(text, style=active().muted))
        self.display = bool(text)
