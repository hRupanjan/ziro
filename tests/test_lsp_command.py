from types import SimpleNamespace

from ziro.lsp.manager import LspServerStatus
from ziro_cli.commands.builtins import SAFE_WHILE_BUSY_COMMANDS, _lsp_command_text


def _st(**kw):
    base = dict(label="pyright-lsp:pyright", plugin_id="claude-plugins-official/pyright-lsp", name="pyright",
                state="running", restarts=0, max_restarts=3, extensions=(".py", ".pyi"),
                command="pyright-langserver", pid=42, last_error="", stderr_tail=())
    return LspServerStatus(**{**base, **kw})


class _Mgr:
    def __init__(self, *statuses):
        self._s = statuses
        self.calls = 0

    def status(self):
        self.calls += 1
        return self._s

    def __getattr__(self, name):  # any other manager method (a spawn, a restart, a tree hash) is a failure
        raise AssertionError(f"/lsp must only read the cached status, not call {name}")


def test_no_manager_or_no_servers():
    msg = "No LSP servers. They come from trusted, active plugins that declare lspServers."
    assert _lsp_command_text(None, "") == msg and _lsp_command_text(_Mgr(), "") == msg


def test_table_and_detail():
    m = _Mgr(_st(), _st(label="ts:typescript", name="typescript", state="missing", pid=None, extensions=(),
                        command="typescript-language-server",
                        last_error='Executable not found in $PATH: "typescript-language-server"'))
    assert _lsp_command_text(m, "").splitlines() == [
        "LSP servers:",
        "  pyright-lsp:pyright  running  restarts 0/3  .py .pyi",
        "  ts:typescript  missing  restarts 0/3  (no files)"]
    detail = _lsp_command_text(m, "typescript")
    assert detail.splitlines()[0] == "ts:typescript  (missing, restarts 0/3)"
    assert 'last error: Executable not found in $PATH: "typescript-language-server"' in detail
    assert _lsp_command_text(m, "nope") == "Unknown LSP server: nope"


def test_registered_and_safe_while_busy():
    from ziro_cli.commands.builtins import register_builtins
    from ziro_cli.commands.registry import CommandRegistry

    r = CommandRegistry()
    register_builtins(r)
    assert r.get("lsp") is not None and r.get("lsp").category == "tools"
    assert "lsp" in SAFE_WHILE_BUSY_COMMANDS


def test_lsp_is_interactive_only_so_a_headless_run_never_prints_it():
    """chat_once (-p) refuses interactive-only commands: nothing from a server reaches a headless run."""
    from ziro_cli.commands.builtins import register_builtins
    from ziro_cli.commands.registry import CommandRegistry

    r = CommandRegistry()
    register_builtins(r)
    assert r.get("lsp").interactive_only is True


def test_sidepane_lsp_section_only_when_servers_exist():
    from ziro_cli.tui.widgets import SidePane

    pane = SidePane()
    pane.update = lambda text: setattr(pane, "last_text", text)
    pane.update_state([], [], [])
    assert "LSP" not in pane.last_text
    pane.update_state([], [], [], [("pyright-lsp:pyright", "running"), ("ts:typescript", "failed")])
    assert "LSP" in pane.last_text and "pyright-lsp:pyright" in pane.last_text and "failed" in pane.last_text


def test_refresh_lsp_badge_posts_states():
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.messages import LspChanged

    posted: list = []
    app = SimpleNamespace(runner=SimpleNamespace(lsp_manager=_Mgr(_st())), post_message=posted.append)
    ZiroTUI._refresh_lsp_badge(app)
    assert isinstance(posted[0], LspChanged) and posted[0].servers == [("pyright-lsp:pyright", "running")]
    app2 = SimpleNamespace(runner=None, post_message=posted.append)
    ZiroTUI._refresh_lsp_badge(app2)
    assert posted[1].servers == []


# ---- what a server or plugin controls is hostile text ----

_EVIL = "evil\x1b[31m\x1b]0;pwn\x07[bold red]x[/bold red]‮\n[link=http://x]y[/link]"


def test_everything_shown_is_clean_text():
    m = _Mgr(_st(label=_EVIL, name=_EVIL, plugin_id=_EVIL, command=_EVIL, state=_EVIL, last_error=_EVIL,
                 extensions=(_EVIL,), stderr_tail=(_EVIL, "ok")))
    for arg in ("", _EVIL):
        out = _lsp_command_text(m, arg)
        assert "\x1b" not in out and "\x07" not in out and "‮" not in out and "\r" not in out
    detail = _lsp_command_text(m, m.status()[0].label)
    assert "\x1b" not in detail and "‮" not in detail
    # one logical line per field: a newline in a server string never forges another row
    assert len(detail.splitlines()) == 9      # header, plugin, command, files, pid, last error, stderr label, 2 lines
    assert max(len(line) for line in detail.splitlines()) < 400


def test_output_is_clipped_and_a_name_cannot_forge_rows():
    long = "a" * 5000
    out = _lsp_command_text(_Mgr(_st(label=long, last_error=long, stderr_tail=tuple([long] * 50))), long[:40])
    assert max(len(line) for line in out.splitlines()) < 400 and len(out.splitlines()) <= 16


def test_secrets_never_reach_the_output():
    tail = ("OPENAI_API_KEY=sk-live-1234567890abcdef", "Authorization: Bearer abcdefghijklmnop1234",
            "token=ghp_abcdefghijklmnop", "connecting to https://user:hunter2@example.com/x",
            "GITHUB_TOKEN: ghp_0123456789abcdefABCD")
    out = _lsp_command_text(_Mgr(_st(last_error="failed with SECRET_VALUE=topsecret99", stderr_tail=tail)),
                            "pyright")
    for leaked in ("sk-live-1234567890abcdef", "abcdefghijklmnop1234", "ghp_", "hunter2", "topsecret99",
                   "0123456789abcdefABCD"):
        assert leaked not in out, leaked
    assert "OPENAI_API_KEY" in out  # the NAME stays, the value goes


def test_only_the_cached_status_is_read():
    m = _Mgr(_st())
    _lsp_command_text(m, "")
    _lsp_command_text(m, "pyright")
    assert m.calls == 2              # status() only; any other attribute raises AssertionError in _Mgr


def test_the_handler_prints_text_not_markup():
    """The REPL console and the TUI log both parse markup in a str: a server string must go through Text."""
    from rich.console import Console
    from rich.text import Text

    from ziro_cli.commands.builtins import _lsp

    printed: list = []

    class _Con:
        def print(self, *a, **k):
            printed.extend(a)

    session = SimpleNamespace(lsp_manager=_Mgr(_st(label="[bold red]boom[/bold red]", name="pyright")))
    _lsp(session, "", _Con())
    assert printed and all(isinstance(x, Text) for x in printed)
    assert "[bold red]boom[/bold red]" in printed[0].plain
    rendered = Console(record=True, width=120, force_terminal=False)
    rendered.print(printed[0])
    assert "[bold red]boom[/bold red]" in rendered.export_text()
    printed.clear()
    _lsp(SimpleNamespace(), "", _Con())                    # no manager at all: a clear message
    assert "No LSP servers" in printed[0].plain


def test_sidepane_escapes_and_cleans_server_strings():
    from ziro_cli.tui.widgets import SidePane

    pane = SidePane()
    pane.update = lambda text: setattr(pane, "last_text", text)
    pane.update_state([], [], [], [("[bold red]x[/bold red]\x1b[2J", "[link=x]running[/link]")])
    assert "\x1b" not in pane.last_text
    assert "[bold red]x" not in pane.last_text.replace("\\[bold red]x", "")  # every '[' of the data is escaped
    from rich.text import Text

    assert "[bold red]x[/bold red]" in Text.from_markup(pane.last_text).plain


def test_badge_refresh_cleans_labels_and_survives_a_failing_manager():
    from ziro_cli.tui.app import ZiroTUI

    posted: list = []
    app = SimpleNamespace(runner=SimpleNamespace(lsp_manager=_Mgr(_st(label="a\x1b[2Jb\n", state="run\x07"))),
                          post_message=posted.append)
    ZiroTUI._refresh_lsp_badge(app)
    label, state = posted[0].servers[0]
    assert "\x1b" not in label and "\n" not in label and "\x07" not in state

    class _Boom:
        def status(self):
            raise RuntimeError("boom")

    posted.clear()
    ZiroTUI._refresh_lsp_badge(SimpleNamespace(runner=SimpleNamespace(lsp_manager=_Boom()),
                                               post_message=posted.append))
    assert posted[0].servers == []


def test_the_message_handler_only_sets_the_store_value():
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.messages import LspChanged

    app = SimpleNamespace(store=SimpleNamespace(lsp_servers=[]))
    ZiroTUI.on_lsp_changed(app, LspChanged(servers=[("a", "running")]))
    assert app.store.lsp_servers == [("a", "running")]


def test_refresh_points_are_wired():
    """The badge refreshes at the plugin refresh points and at turn end (the UI thread), never from the LSP loop."""
    import inspect

    from ziro_cli.tui.app import ZiroTUI

    assert "_refresh_lsp_badge()" in inspect.getsource(ZiroTUI._refresh_plugin_sidebar)
    assert "_refresh_lsp_badge()" in inspect.getsource(ZiroTUI._finalize_turn)


async def test_the_badge_paints_in_a_real_app_at_turn_end_and_a_thread_post_is_safe():
    """Real Textual app: the side pane shows the LSP section after a turn; a message posted from another
    thread (what a manager callback would do) lands on the UI thread, never touching a widget directly."""
    import threading

    from tests.test_tui import _FakeRunner
    from ziro_cli.tui.messages import LspChanged
    from ziro_cli.tui.widgets import ChatInput, SidePane
    from ziro_cli.tui.app import ZiroTUI

    runner = _FakeRunner(reply="ok", emit_state=True)
    runner.lsp_manager = _Mgr(_st(), _st(label="ts:typescript", name="typescript", state="failed"))
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        pane = app.query_one(SidePane)
        assert "LSP" not in pane.last_text
        app.query_one(ChatInput).value = "hello"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "LSP" in pane.last_text and "pyright-lsp:pyright" in pane.last_text and "failed" in pane.last_text
        seen: list[int] = []
        orig = pane.update_state

        def spy(*a, **k):
            seen.append(threading.get_ident())
            return orig(*a, **k)

        pane.update_state = spy  # type: ignore[method-assign]
        t = threading.Thread(target=lambda: app.post_message(LspChanged(servers=[("x:y", "running")])))
        t.start()
        t.join()
        await pilot.pause()
        assert "x:y" in pane.last_text and seen and set(seen) == {threading.get_ident()}
