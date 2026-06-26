"""The MCP Control Panel for the DeepAgent TUI (F17).

A :class:`textual.screen.ModalScreen` that renders the live MCP server topology
from :meth:`McpManager.status` (F18) and maps Connect / Disconnect / Reconnect
buttons to the manager's async methods. Every mutating call runs in a Textual
worker (never on the UI thread) and refreshes the affected row from the manager's
post-call ``status()`` snapshot. The panel NEVER touches the ToolRegistry — the
manager re-ingests tools itself, so a reconnect makes tools reappear in
``search_tools`` automatically.

The panel awaits manager coroutines through a ``submit`` callable handed in by the
app (``DeepAgentTUI._submit``), which marshals onto the graph loop the manager
lives on. In tests ``submit`` simply awaits inline.

OAuth is delegated entirely to F18: this module runs no authorization-code or
device-code flow and handles no credentials. :class:`OAuthPromptModal` only
*renders* a device-code prompt (verification URI + user code) F18 hands back.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Awaitable, Callable

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Static

from app.tui.theme import active

if TYPE_CHECKING:
    from app.tools.mcp_manager import McpManager
    from app.tools.mcp_models import ServerStatus

# A "submit" maps a coroutine onto the loop the manager lives on. The app passes
# DeepAgentTUI._submit (graph-loop marshalling); tests pass an inline awaiter.
Submit = Callable[[Awaitable[Any]], Awaitable[Any]]

_STATE_GLYPH = {
    "connected": "●",
    "connecting": "◐",
    "disconnected": "○",
    "error": "✕",
}


class McpPanel(ModalScreen[None]):
    """Render + drive ``McpManager`` (F18). Dismisses with ``None`` (view-only)."""

    BINDINGS = [
        ("escape", "dismiss", "Close"),
        ("c", "act('connect')", "Connect"),
        ("d", "act('disconnect')", "Disconnect"),
        ("r", "act('reconnect')", "Reconnect"),
        ("f", "refresh", "Refresh"),
        ("enter", "toggle_tools", "Tools"),
    ]

    def __init__(self, manager: "McpManager", submit: Submit) -> None:
        super().__init__()
        self._manager = manager
        self._submit = submit
        self._busy: set[str] = set()       # servers with an in-flight action
        self._expanded: str | None = None  # server whose tools sub-panel is open

    def compose(self) -> ComposeResult:
        with Vertical(id="mcp-panel"):
            yield Static("MCP servers", id="mcp-title")
            table: DataTable = DataTable(id="mcp-table", cursor_type="row")
            table.add_columns("server", "state", "transport", "auth", "tools")
            yield table
            yield Static("", id="mcp-detail")   # tools list / last_error of the selected row
            with Horizontal(id="mcp-actions"):
                yield Button("Connect", id="mcp-connect")
                yield Button("Disconnect", id="mcp-disconnect")
                yield Button("Reconnect", id="mcp-reconnect")
                yield Button("Refresh", id="mcp-refresh")
                yield Button("Close", id="mcp-close")

    def on_mount(self) -> None:
        self._render_table()

    # ---- rendering -------------------------------------------------------

    def _render_table(self) -> None:
        """Repaint every row from manager.status() (a cheap, synchronous snapshot)."""
        table = self.query_one("#mcp-table", DataTable)
        cursor = table.cursor_coordinate
        table.clear()
        for st in self._manager.status().values():
            table.add_row(*self._row_cells(st), key=st.name)
        # keep the cursor where it was (clamped) so an action's repaint doesn't jump
        if table.row_count:
            try:
                table.cursor_coordinate = cursor
            except Exception:  # noqa: BLE001 — out-of-range after a removal
                pass
        self._render_detail()

    def _row_cells(self, st: "ServerStatus") -> tuple[str, str, str, str, str]:
        p = active()
        # spinner glyph while an action is in flight (state forced to connecting)
        state = "connecting" if st.name in self._busy else st.state
        glyph = _STATE_GLYPH.get(state, "?")
        color = {"connected": p.secondary, "error": p.error,
                 "connecting": p.primary}.get(state, p.muted)
        lock = "🔒" if st.auth_kind == "oauth" else ""
        return (
            st.name,
            f"[{color}]{glyph} {state}[/{color}]",
            st.transport,
            f"{st.auth_kind} {lock}".strip(),
            str(st.tool_count),
        )

    def _selected_server(self) -> str | None:
        table = self.query_one("#mcp-table", DataTable)
        if table.row_count == 0:
            return None
        cell_key = table.coordinate_to_cell_key(table.cursor_coordinate)
        row_key = cell_key.row_key
        return str(row_key.value) if row_key and row_key.value is not None else None

    def _render_detail(self) -> None:
        """Bottom strip: expanded tools list, or last_error for the selected row."""
        name = self._expanded or self._selected_server()
        detail = self.query_one("#mcp-detail", Static)
        if not name:
            detail.update("")
            return
        st = self._manager.status().get(name)
        if st is None:
            detail.update("")
            return
        p = active()
        if st.state == "error" and st.last_error:
            detail.update(f"[{p.error}]error:[/{p.error}] {st.last_error}")
        elif self._expanded == name and st.tools:
            rows = "\n".join(f"  [dim]-[/dim] {t}" for t in st.tools)
            detail.update(f"[b]{name} tools[/b]\n{rows}")
        elif self._expanded == name:
            detail.update(f"[dim]{name}: no tools[/dim]")
        else:
            detail.update("")

    # ---- actions (all run in workers; never block the UI loop) -----------

    def action_toggle_tools(self) -> None:
        sel = self._selected_server()
        self._expanded = None if self._expanded == sel else sel
        self._render_detail()

    def action_refresh(self) -> None:
        self._render_table()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        """Selecting a different row refreshes the detail strip (error / tools)."""
        self._render_detail()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "mcp-close":
            self.dismiss(None)
        elif bid == "mcp-refresh":
            self._render_table()
        elif bid.startswith("mcp-"):
            self.action_act(bid.removeprefix("mcp-"))  # connect|disconnect|reconnect

    def action_act(self, verb: str) -> None:
        server = self._selected_server()
        if server is None or server in self._busy:
            return
        self._busy.add(server)
        self._render_table()           # show the connecting spinner immediately
        self._run_action(verb, server)

    @work(exclusive=False)             # one worker PER server → parallel-safe
    async def _run_action(self, verb: str, server: str) -> None:
        """Await the manager method on the graph loop, then refresh the row.

        ``manager.<verb>`` is non-raising (F18): it returns ServerStatus(error,...)
        on failure rather than throwing. We keep a guard only so the UI never wedges.
        """
        method = getattr(self._manager, verb)            # connect|disconnect|reconnect
        try:
            await self._submit(method(server))           # graph-loop marshalled
        except Exception as exc:                          # never wedge the panel
            self.app.bell()
            self.query_one("#mcp-detail", Static).update(
                f"[{active().error}]{verb} failed:[/{active().error}] {exc}"
            )
        finally:
            self._busy.discard(server)
            self._render_table()                          # reflect the returned status


class OAuthPromptModal(ModalScreen[None]):
    """Display an F18 device-code prompt; dismiss when the user has authorized.

    F17 does NOT implement OAuth — it only renders what F18 hands it (verification
    URI + user code) and lets the user dismiss once they've completed it in a
    browser. The actual poll/exchange runs inside the manager (F18)."""

    BINDINGS = [("escape", "dismiss", "Done")]

    def __init__(self, verification_uri: str, user_code: str) -> None:
        super().__init__()
        self._uri, self._code = verification_uri, user_code

    def compose(self) -> ComposeResult:
        with Vertical(id="mcp-oauth"):
            yield Static("Authorize this MCP server", id="mcp-oauth-title")
            yield Static(f"Open: [u]{self._uri}[/u]")
            yield Static(f"Enter code: [b]{self._code}[/b]")
            yield Button("Done", id="oauth-done")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)
