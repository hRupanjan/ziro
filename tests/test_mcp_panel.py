"""F17 — MCP Control Panel (TUI panel + REPL `/mcp` table).

All offline. A *stub* ``McpManager`` (a dataclass holding a
``dict[str, ServerStatus]`` whose ``connect`` / ``disconnect`` / ``reconnect``
mutate it and return the resulting row) stands in for the real F18 manager — no
real MCP, no network. The panel is driven through Textual's ``run_test()`` pilot
(the interactive alt-screen TUI cannot be live-driven here); the REPL table path
is unit-tested directly.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from typing import cast

from ziro.tools.mcp_models import AuthKind, ServerStatus, Transport


# --------------------------------------------------------------------------- #
# Stub manager (matches the F18 public contract used by F17)
# --------------------------------------------------------------------------- #


@dataclass
class StubManager:
    """Mimics ``McpManager`` for the four methods F17 drives. Records calls."""

    servers: dict[str, ServerStatus] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    # if a server name is in ``fail``, (re)connect returns state="error"
    fail: set[str] = field(default_factory=set)
    # an optional latch coroutine event to hold an action mid-flight
    gate: asyncio.Event | None = None

    def status(self) -> dict[str, ServerStatus]:
        return dict(self.servers)

    async def connect(self, name: str) -> ServerStatus:
        self.calls.append(("connect", name))
        if self.gate is not None:
            await self.gate.wait()
        if name in self.fail:
            st = ServerStatus(name=name, state="error", last_error="boom")
        else:
            st = ServerStatus(
                name=name, state="connected", transport="stdio",
                tool_count=2, tools=[f"{name}:a", f"{name}:b"],
            )
        self.servers[name] = st
        return st

    async def disconnect(self, name: str) -> ServerStatus:
        self.calls.append(("disconnect", name))
        prev = self.servers.get(name) or ServerStatus(name=name)
        st = prev.model_copy(
            update={"state": "disconnected", "tool_count": 0, "tools": [],
                    "last_error": None}
        )
        self.servers[name] = st
        return st

    async def reconnect(self, name: str) -> ServerStatus:
        self.calls.append(("reconnect", name))
        if self.gate is not None:
            await self.gate.wait()
        if name in self.fail:
            st = ServerStatus(name=name, state="error", last_error="boom")
        else:
            st = ServerStatus(
                name=name, state="connected", transport="stdio",
                tool_count=3, tools=[f"{name}:x", f"{name}:y", f"{name}:z"],
            )
        self.servers[name] = st
        return st


def make_manager(**states: ServerStatus) -> StubManager:
    return StubManager(servers=dict(states))


def _down(name: str, transport: Transport = "stdio",
          auth_kind: AuthKind = "none") -> ServerStatus:
    return ServerStatus(name=name, state="disconnected", transport=transport,
                        auth_kind=auth_kind)


def _up(name: str, n: int = 2, transport: Transport = "stdio") -> ServerStatus:
    return ServerStatus(
        name=name, state="connected", transport=transport, tool_count=n,
        tools=[f"{name}:t{i}" for i in range(n)],
    )


def _err(name: str, msg: str = "boom") -> ServerStatus:
    return ServerStatus(name=name, state="error", last_error=msg)


# An inline submit: the panel hands us a coroutine; we record + await it (the
# graph-loop marshalling is exercised in the app, not here).
def make_submit(record: list) -> Any:
    async def _submit(coro: Any) -> Any:
        record.append(coro)
        return await coro
    return _submit


# --------------------------------------------------------------------------- #
# Panel: a tiny host App (mirrors the run_test idiom in test_tui.py)
# --------------------------------------------------------------------------- #


def _styles_path() -> str:
    from pathlib import Path
    import ziro_cli.tui.app as tui_app
    return str(Path(tui_app.__file__).with_name("styles.tcss"))


def _make_host_app(manager: StubManager, submit: Any):
    from textual.app import App, ComposeResult

    from ziro_cli.tui.mcp_panel import McpPanel

    class Host(App):
        CSS_PATH = _styles_path()

        def compose(self) -> ComposeResult:
            from textual.widgets import Static
            yield Static("host")

        def on_mount(self) -> None:
            self.push_screen(McpPanel(cast(Any, manager), submit=submit))

    return Host()


def _table(app):
    from textual.widgets import DataTable
    return app.screen.query_one("#mcp-table", DataTable)


def _static_text(widget) -> str:
    """Markup-stripped text of a Static (works across Textual content models)."""
    rendered = widget.render()
    plain = getattr(rendered, "plain", None)
    return plain if plain is not None else str(rendered)


def _detail_text(app) -> str:
    from textual.widgets import Static
    return _static_text(app.screen.query_one("#mcp-detail", Static))


def _panel(app):
    from ziro_cli.tui.mcp_panel import McpPanel
    return app.screen if isinstance(app.screen, McpPanel) else app.query_one(McpPanel)


# --------------------------------------------------------------------------- #
# Panel render
# --------------------------------------------------------------------------- #


async def test_panel_lists_every_server_with_state_and_tools():
    mgr = make_manager(
        alpha=_up("alpha", 2),
        beta=_down("beta", transport="sse"),
        gamma=ServerStatus(name="gamma", state="connected", transport="streamable_http",
                           auth_kind="oauth", tool_count=1, tools=["gamma:only"]),
    )
    app = _make_host_app(mgr, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        table = _table(app)
        assert table.row_count == 3
        # collect the rendered cell text for assertions
        rows = {
            str(rk.value): [str(c) for c in table.get_row(rk)]
            for rk in table.rows
        }
        assert "alpha" in rows and "beta" in rows and "gamma" in rows
        # state cells carry the live state word
        assert "connected" in rows["alpha"][1]
        assert "disconnected" in rows["beta"][1]
        # transport column
        assert rows["beta"][2] == "sse"
        assert rows["gamma"][2] == "streamable_http"
        # auth column shows a lock glyph only for oauth
        assert "oauth" in rows["gamma"][3] and "🔒" in rows["gamma"][3]
        assert "🔒" not in rows["alpha"][3]
        # tool count
        assert rows["alpha"][4] == "2"
        assert rows["beta"][4] == "0"


async def test_table_is_focused_on_mount():
    """Arrow keys must traverse rows — the table has to hold focus when the panel
    opens (regression: it opened unfocused, so up/down reached nothing)."""
    mgr = make_manager(alpha=_up("alpha", 2), beta=_down("beta"))
    app = _make_host_app(mgr, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.focused is _table(app)
        # down arrow moves the row cursor (was at row 0)
        start = _table(app).cursor_coordinate.row
        await pilot.press("down")
        await pilot.pause()
        assert _table(app).cursor_coordinate.row == start + 1


async def test_enter_opens_tools_modal_with_specs():
    from ziro.tools.mcp_models import ServerStatus, ToolSpec
    from ziro_cli.tui.mcp_panel import McpPanel, McpToolsModal

    st = ServerStatus(
        name="alpha", state="connected", transport="stdio", tool_count=1,
        tools=["alpha:search"],
        tool_specs=[ToolSpec(name="search", args="query: str, k?: int",
                             description="Semantic search over docs.")],
    )
    mgr = make_manager(alpha=st)
    app = _make_host_app(mgr, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        _panel(app).action_peek_tools()
        await pilot.pause()
        assert isinstance(app.screen, McpToolsModal)
        from textual.widgets import Static, Markdown, Button
        sigs = " ".join(_static_text(w) for w in app.screen.query(Static))
        assert "search(query: str, k?: int)" in sigs
        # description renders as a Markdown block (not a Static)
        md = " ".join(w.source for w in app.screen.query(Markdown))
        assert "Semantic search over docs." in md
        # the tools peek is opened FROM the panel, so its exit reads "Back" and
        # dismissing returns to the still-open panel (not all the way to chat).
        back = app.screen.query_one("#mcp-tools-close", Button)
        assert "Back" in str(back.label)
        back.press()
        await pilot.pause()
        assert isinstance(app.screen, McpPanel)  # back to the panel, not chat


async def test_tools_modal_falls_back_to_bare_names_without_specs():
    """A connected server with no tool_specs (per-call fetch path / stub) still
    peeks its qualified tool names rather than showing nothing."""
    from ziro_cli.tui.mcp_panel import McpToolsModal

    mgr = make_manager(alpha=_up("alpha", 2))  # _up sets tools, not tool_specs
    app = _make_host_app(mgr, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        _panel(app).action_peek_tools()
        await pilot.pause()
        assert isinstance(app.screen, McpToolsModal)
        from textual.widgets import Static
        text = " ".join(_static_text(w) for w in app.screen.query(Static))
        assert "alpha:t0" in text and "alpha:t1" in text


async def test_enter_key_on_focused_table_opens_modal():
    """Pressing Enter (DataTable consumes it as RowSelected) must still open the
    peek modal — the panel handles RowSelected, not just the screen binding."""
    from ziro.tools.mcp_models import ServerStatus, ToolSpec
    from ziro_cli.tui.mcp_panel import McpToolsModal

    st = ServerStatus(
        name="alpha", state="connected", tool_count=1, tools=["alpha:search"],
        tool_specs=[ToolSpec(name="search", args="q: str", description="Find.")],
    )
    app = _make_host_app(make_manager(alpha=st), make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.focused is _table(app)
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, McpToolsModal)


async def test_app_check_action_lets_arrows_through_to_modal():
    """The priority Up/Down suggestion bindings must yield to a modal so the panel's
    table receives arrow keys (root cause of the no-traversal bug)."""
    from tests.test_tui import _FakeRunner
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.mcp_panel import McpPanel

    runner = _FakeRunner()
    runner.mcp_manager = make_manager(alpha=_up("alpha"))  # type: ignore[attr-defined]
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        # no modal + the suggestion popup showing → suggestion nav enabled (Up/Down
        # move the highlight). (Popup hidden correctly returns False so arrows reach
        # the input — see test_up_arrow_moves_cursor_between_lines_when_no_popup.)
        from ziro_cli.tui.widgets import CommandSuggestions

        app.query_one(CommandSuggestions).update_for("/a")
        assert app.check_action("suggest_move", (1,)) is True
        await app._handle_command("/mcp")
        await pilot.pause()
        assert isinstance(app.screen, McpPanel)
        # modal up → suggestion nav disabled (keys fall through to the table)
        assert app.check_action("suggest_move", (1,)) is False
        assert app.check_action("complete_command", ()) is False


async def test_enter_on_disconnected_row_opens_no_modal():
    from ziro_cli.tui.mcp_panel import McpPanel
    mgr = make_manager(beta=_down("beta"))
    app = _make_host_app(mgr, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        _panel(app).action_peek_tools()
        await pilot.pause()
        assert isinstance(app.screen, McpPanel)  # still the panel, no modal pushed


async def test_poll_repaints_on_background_state_change():
    """The diff poll must surface a state change the panel didn't initiate."""
    mgr = make_manager(alpha=_down("alpha"))
    app = _make_host_app(mgr, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        # mutate the manager's snapshot out-of-band (as a background drop would)
        mgr.servers["alpha"] = _up("alpha", 4)
        _panel(app)._poll()
        await pilot.pause()
        cells = [str(c) for c in _table(app).get_row("alpha")]
        assert "connected" in cells[1]
        assert cells[4] == "4"


async def test_poll_is_noop_when_unchanged():
    """An idle tick must not repaint (no cursor jump / flicker)."""
    mgr = make_manager(alpha=_up("alpha", 2), beta=_up("beta", 1))
    app = _make_host_app(mgr, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = _panel(app)
        calls = {"n": 0}
        orig = panel._render_table
        panel._render_table = lambda: (calls.__setitem__("n", calls["n"] + 1), orig())[1]  # type: ignore
        panel._poll()  # nothing changed
        await pilot.pause()
        assert calls["n"] == 0


async def test_error_row_renders_last_error_in_detail():
    mgr = make_manager(bad=_err("bad", "auth failed"))
    app = _make_host_app(mgr, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        # an error row surfaces its last_error in the detail strip on selection
        detail = _detail_text(app)
        assert "auth failed" in detail


async def test_plugin_controlled_server_name_and_error_never_parse_as_markup():
    """A plugin's .mcp.json server name is attacker text: '[/dim]' used to raise MarkupError."""
    mgr = make_manager(**{"[/dim]": _err("[/dim]", "[red]boom[/red]")})
    app = _make_host_app(mgr, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert "[/dim]" in str(_table(app).get_row_at(0)[0]).replace("\\[", "[")
        assert "[red]boom[/red]" in _detail_text(app)


# --------------------------------------------------------------------------- #
# Worker actions → row refresh
# --------------------------------------------------------------------------- #


async def test_reconnect_action_runs_in_worker_and_refreshes_row():
    mgr = make_manager(alpha=_down("alpha"))
    record: list = []
    app = _make_host_app(mgr, make_submit(record))
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = _panel(app)
        panel.action_act("reconnect")
        await app.workers.wait_for_complete()
        await pilot.pause()
        # the manager method was driven exactly once via submit (graph-loop path)
        assert ("reconnect", "alpha") in mgr.calls
        assert len(record) == 1  # the panel handed the coroutine to submit
        # the row repainted from the returned ServerStatus
        table = _table(app)
        cells = [str(c) for c in table.get_row("alpha")]
        assert "connected" in cells[1]
        assert cells[4] == "3"  # reconnect returns 3 tools in the stub


async def test_disconnect_action_zeroes_tools():
    mgr = make_manager(alpha=_up("alpha", 5))
    app = _make_host_app(mgr, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = _panel(app)
        panel.action_act("disconnect")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert ("disconnect", "alpha") in mgr.calls
        cells = [str(c) for c in _table(app).get_row("alpha")]
        assert "disconnected" in cells[1]
        assert cells[4] == "0"


async def test_failure_path_leaves_row_error_with_detail():
    mgr = make_manager(alpha=_down("alpha"))
    mgr.fail.add("alpha")
    app = _make_host_app(mgr, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = _panel(app)
        panel.action_act("reconnect")
        await app.workers.wait_for_complete()
        await pilot.pause()
        cells = [str(c) for c in _table(app).get_row("alpha")]
        assert "error" in cells[1]
        assert "boom" in _detail_text(app)


async def test_busy_guard_rejects_second_action_while_in_flight():
    gate = asyncio.Event()
    mgr = make_manager(alpha=_down("alpha"))
    mgr.gate = gate
    app = _make_host_app(mgr, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        panel = _panel(app)
        panel.action_act("reconnect")   # first press → in flight (gated)
        await pilot.pause()
        # row shows the connecting spinner synchronously
        cells = [str(c) for c in _table(app).get_row("alpha")]
        assert "connecting" in cells[1]
        panel.action_act("reconnect")   # second press → rejected (busy)
        await pilot.pause()
        gate.set()                      # release the in-flight worker
        await app.workers.wait_for_complete()
        await pilot.pause()
        # only ONE reconnect ran despite two presses
        assert mgr.calls.count(("reconnect", "alpha")) == 1


async def test_close_button_dismisses_panel():
    mgr = make_manager(alpha=_up("alpha"))
    app = _make_host_app(mgr, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.mcp_panel import McpPanel
        assert isinstance(app.screen, McpPanel)
        from textual.widgets import Button
        app.screen.query_one("#mcp-close", Button).press()
        await pilot.pause()
        assert not isinstance(app.screen, McpPanel)


# --------------------------------------------------------------------------- #
# App wiring: Ctrl+M / /mcp open the panel; missing manager guarded
# --------------------------------------------------------------------------- #


async def test_tui_open_mcp_pushes_panel():
    from tests.test_tui import _FakeRunner
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.mcp_panel import McpPanel

    runner = _FakeRunner()
    runner.mcp_manager = make_manager(alpha=_up("alpha"))  # type: ignore[attr-defined]
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        handled = await app._handle_command("/mcp")
        assert handled is True
        await pilot.pause()
        assert isinstance(app.screen, McpPanel)
        assert runner.runs == []  # no model turn


async def test_tui_mcp_without_manager_shows_notice():
    from tests.test_tui import _FakeRunner
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.mcp_panel import McpPanel
    from ziro_cli.tui.widgets import TranscriptLog

    runner = _FakeRunner()  # no mcp_manager attribute set → None
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        handled = await app._handle_command("/mcp")
        assert handled is True
        await pilot.pause()
        assert not isinstance(app.screen, McpPanel)
        log = app.query_one(TranscriptLog)
        text = "".join(strip.text for strip in log.lines).lower()
        assert "unavailable" in text


# --------------------------------------------------------------------------- #
# REPL /mcp table
# --------------------------------------------------------------------------- #


def _repl_session(manager: Any):
    from tests.test_commands import make_session
    s = make_session()
    s.mcp_manager = manager
    return s


class FakeConsole:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def print(self, *args: Any, **kwargs: Any) -> None:
        # render rich renderables (e.g. Table) to text for assertions
        for a in args:
            if hasattr(a, "__rich_console__") or a.__class__.__name__ == "Table":
                from rich.console import Console as _C
                import io
                buf = io.StringIO()
                _C(file=buf, width=200).print(a)
                self.lines.append(buf.getvalue())
            else:
                self.lines.append(str(a))

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def test_repl_mcp_prints_status_table():
    from ziro_cli.commands.builtins import _mcp

    mgr = make_manager(
        alpha=_up("alpha", 2),
        gamma=ServerStatus(name="gamma", state="connected", transport="streamable_http",
                           auth_kind="oauth", tool_count=1, tools=["gamma:only"]),
    )
    s = _repl_session(mgr)
    con = FakeConsole()
    res = _mcp(s, "", con)
    assert res.handled is True
    assert "alpha" in con.text
    assert "gamma" in con.text
    assert "🔒" in con.text  # oauth lock glyph


def test_repl_mcp_table_escapes_plugin_controlled_name():
    from ziro_cli.commands.builtins import _mcp

    import io

    from rich.console import Console

    s = _repl_session(make_manager(**{"[/dim]": _err("[/dim]", "[red]boom")}))
    for arg in ("", "[/dim]"):  # a real Console, so a markup error would raise
        buf = io.StringIO()
        _mcp(s, arg, Console(file=buf, width=200))
        assert "[/dim]" in buf.getvalue()


def test_repl_mcp_server_arg_lists_tools():
    from ziro_cli.commands.builtins import _mcp

    mgr = make_manager(alpha=_up("alpha", 2))
    s = _repl_session(mgr)
    con = FakeConsole()
    _mcp(s, "alpha", con)
    assert "alpha:t0" in con.text
    assert "alpha:t1" in con.text


def test_repl_mcp_unknown_server_reported():
    from ziro_cli.commands.builtins import _mcp

    mgr = make_manager(alpha=_up("alpha"))
    s = _repl_session(mgr)
    con = FakeConsole()
    _mcp(s, "nope", con)
    assert "nope" in con.text.lower()


def test_repl_mcp_no_manager_notice():
    from ziro_cli.commands.builtins import _mcp

    s = _repl_session(None)
    con = FakeConsole()
    _mcp(s, "", con)
    assert "unavailable" in con.text.lower()


def test_repl_mcp_empty_config_notice():
    from ziro_cli.commands.builtins import _mcp

    s = _repl_session(make_manager())  # no servers
    con = FakeConsole()
    _mcp(s, "", con)
    assert "no mcp servers" in con.text.lower()


def test_repl_mcp_makes_no_graph_invoke():
    """The /mcp REPL handler must never invoke the graph (no model turn)."""
    from ziro_cli.commands.builtins import _mcp

    invoked: dict[str, bool] = {}

    class _Graph:
        async def ainvoke(self, *a: Any, **k: Any) -> Any:
            invoked["yes"] = True

    mgr = make_manager(alpha=_up("alpha"))
    s = _repl_session(mgr)
    s.graph = _Graph()
    _mcp(s, "", FakeConsole())
    assert "yes" not in invoked


# --------------------------------------------------------------------------- #
# Command registration / parity
# --------------------------------------------------------------------------- #


def test_mcp_command_registered_and_in_help():
    from ziro_cli.commands.registry import CommandRegistry
    from ziro_cli.commands.builtins import register_builtins

    r = CommandRegistry()
    register_builtins(r)
    assert r.get("mcp") is not None
    assert "mcp" in {c.name for c in r.all()}


# --------------------------------------------------------------------------- #
# OAuth prompt modal (delegated; no token handling)
# --------------------------------------------------------------------------- #


async def test_oauth_prompt_modal_renders_uri_and_code_and_dismisses():
    from textual.app import App, ComposeResult

    from ziro_cli.tui.mcp_panel import OAuthPromptModal

    class Host(App):
        CSS_PATH = _styles_path()

        def compose(self) -> ComposeResult:
            from textual.widgets import Static
            yield Static("host")

        def on_mount(self) -> None:
            self.push_screen(OAuthPromptModal("https://auth.example/device", "WXYZ-1234"))

    app = Host()
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import Static, Button
        texts = " ".join(_static_text(w) for w in app.screen.query(Static))
        assert "https://auth.example/device" in texts
        assert "WXYZ-1234" in texts
        assert isinstance(app.screen, OAuthPromptModal)
        app.screen.query_one("#oauth-done", Button).press()
        await pilot.pause()
        assert not isinstance(app.screen, OAuthPromptModal)


def test_mcp_panel_module_has_no_token_or_registry_code():
    """F17 contains no PKCE/token/registry mutation — the panel only renders +
    drives the manager API."""
    from pathlib import Path
    import ziro_cli.tui.mcp_panel as m

    src = Path(m.__file__).read_text(encoding="utf-8")
    lowered = src.lower()
    for banned in ("access_token", "client_secret", "pkce", "index_descriptions",
                   "reingest", "token_url"):
        assert banned not in lowered, f"mcp_panel.py must not reference {banned}"
