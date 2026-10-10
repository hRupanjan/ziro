"""Tests for TUI chrome cleanup: ContextBadge widget + version helper (F-TUI-1)."""

from ziro.compaction.models import CompactionConfig
from ziro_cli.tui.widgets import ContextBadge, HeaderBar, HeaderWorkspace, _ziro_version


def test_header_workspace_middle_truncates_keeping_ends():
    w = HeaderWorkspace()
    w.set_path(r"d:\Lab\PythonPractice\some\very\deep\nested\deepagent_test")
    assert "deepagent_test" in w.last_text  # basename kept
    # last_text carries a leading "[<muted-color>]" markup tag (see HeaderWorkspace.
    # set_path) before the elided text itself — check the drive letter right after it.
    body = w.last_text.split("]", 1)[1]
    assert body.startswith("d:") or body.startswith(r"d:\\")  # drive kept
    assert "…" in w.last_text                                              # elided middle


def test_header_workspace_escapes_brackets():
    w = HeaderWorkspace()
    w.set_path(r"d:\weird[name]\proj")
    assert r"\[" in w.last_text  # '[' escaped, never raw markup


def test_header_identity_carries_flavour_and_agent_not_version():
    # The version + wordmark now live in HeaderBrand (upper-left); HeaderBar (upper-
    # right) carries only ``flavour › agent``.
    h = HeaderBar()
    h.set_session(agent="Generalist", model="minimax/minimax-m3", flavour="chat")
    assert "Generalist" in h.last_text
    assert "chat" in h.last_text
    assert _ziro_version() not in h.last_text


def test_header_brand_carries_wordmark_and_version():
    from ziro_cli.tui.widgets import HeaderBrand

    b = HeaderBrand()
    b.on_mount()  # renders once (version is fixed for the process)
    assert "ZIRO" in b.last_text
    assert _ziro_version() in b.last_text


def test_ziro_version_short():
    v = _ziro_version()
    assert v.startswith("v")
    assert v.count(".") <= 2  # short form, not the full dev+local string
    # A repo checkout has hatch-vcs metadata — "vdev" here means the badge's
    # import path broke again (it must read ziro.__version__, which is exported,
    # not __version_tuple__, which is not).
    assert v != "vdev"


def test_context_badge_hidden_until_usage():
    b = ContextBadge()
    b.configure(model="x", cfg=CompactionConfig(), provider=None)
    b.update_usage(None)
    assert b.display is False


def test_resume_flag_aliases_thread():
    from ziro_cli.main import _build_parser  # extract the parser (see Step 3)
    args = _build_parser().parse_args(["--resume", "abc123"])
    assert args.thread == "abc123"


def test_resume_and_thread_agree():
    from ziro_cli.main import _build_parser
    args = _build_parser().parse_args(["--thread", "x", "--resume", "x"])
    assert args.thread == "x"


def test_context_badge_shows_count_and_gauge_tooltip():
    b = ContextBadge()
    b.configure(model=None, cfg=CompactionConfig(), provider=None)
    b.update_usage(25_000)
    assert b.display is True
    assert "/" in b.last_text            # "<used> / <usable>"
    assert "K" in b.last_text            # K-formatted
    assert b.tooltip and "%" in str(b.tooltip)  # hover gauge carries a percentage


def test_new_thread_id_is_pure_uuid():
    import uuid as _uuid

    from ziro.runtime import runner as R

    # new_thread() only rewrites self.thread_id from user_id/agent — call it on a
    # lightweight object to avoid standing up a full runner.
    class _Stub:
        user_id = "alice"

        class profile:  # noqa: N801
            agent_id = "default"

        def _close_bash_session(self):
            pass

        def _build_config(self):
            return None

        new_thread = R.TurnRunner.new_thread

    s = _Stub()
    s.new_thread()
    assert "_" not in s.thread_id
    assert len(s.thread_id) == 32
    _uuid.UUID(hex=s.thread_id)  # parses as a uuid4 hex


def test_terminal_title_from_thread(monkeypatch):
    from ziro_cli.tui.app import ZiroTUI
    from ziro.state import threads_index as ti

    # Create a minimal mock that looks like ZiroTUI without Textual infrastructure
    class MockApp:
        def __init__(self):
            self.title = ""
            self.sub_title = ""
            self.runner = None

    app = MockApp()
    class _R:  # minimal runner stand-in
        thread_id = "abc123"
    app.runner = _R()
    monkeypatch.setattr(ti, "load_index", lambda: {"abc123": {"title": "Launch Plan"}})
    # Bind the method to our mock object
    ZiroTUI._set_terminal_title(app)
    assert app.title == "Launch Plan"
    assert app.sub_title == "ziro"


def test_footer_hides_thread_by_default(monkeypatch):
    from ziro_cli.tui import widgets as W
    monkeypatch.setattr(W, "get_show_thread_in_footer", lambda: False, raising=False)
    f = W.StatusFooter()
    f.set_session(agent="A", thread="abc123", model="m")
    assert "thread:" not in f.last_text
    assert "agent: A" in f.last_text


def test_footer_shows_thread_when_pref_on(monkeypatch):
    from ziro_cli.tui import widgets as W
    monkeypatch.setattr(W, "get_show_thread_in_footer", lambda: True, raising=False)
    f = W.StatusFooter()
    f.set_session(agent="A", thread="abc123", model="m")
    assert "thread: abc123" in f.last_text


def test_ui_pref_thread_footer_roundtrip(tmp_path, monkeypatch):
    from ziro.core import ui_prefs
    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "ui_prefs.json")
    assert ui_prefs.get_show_thread_in_footer() is False   # default off
    ui_prefs.set_show_thread_in_footer(True)
    assert ui_prefs.get_show_thread_in_footer() is True


async def test_sidebar_toggle_default_off():
    """#side starts hidden (session-only, no persistence); Ctrl+G's action and
    /sidebar both flip it."""
    from tests.test_tui import _FakeRunner
    from ziro_cli.tui.app import ZiroTUI

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        side = app.query_one("#side")
        assert side.display is False  # default OFF
        app.action_toggle_sidebar()
        await pilot.pause()
        assert side.display is True
        app.action_toggle_sidebar()
        await pilot.pause()
        assert side.display is False


async def test_sidebar_command_toggles_via_handle_command():
    from tests.test_tui import _FakeRunner
    from ziro_cli.tui.app import ZiroTUI

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        side = app.query_one("#side")
        assert side.display is False
        handled = await app._handle_command("/sidebar")
        assert handled is True
        await pilot.pause()
        assert side.display is True


def test_sidebar_is_safe_while_busy():
    from ziro_cli.commands.builtins import is_safe_while_busy

    assert is_safe_while_busy("/sidebar") is True


async def test_header_workspace_recolors_on_live_theme_switch():
    """HeaderWorkspace bakes active().muted into markup at set_path() time (like
    HeaderBar bakes primary/secondary). A live /settings theme switch must
    re-run set_path so the path doesn't keep the old palette's color until
    relaunch. Mirrors test_settings_theme_edit_posts_theme_changed in test_tui.py."""
    import ziro_cli.tui.theme as theme_mod
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.screens.wizard import SettingsResult
    from tests.test_tui import _FakeRunner

    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        ws = app.query_one(HeaderWorkspace)
        before = ws.last_text
        assert theme_mod.active().name == "ziro"
        try:
            handled = await app._handle_command("/settings")
            assert handled is True
            theme_mod.set_active("nord")  # as if the wizard theme section applied it
            app.screen.dismiss(SettingsResult("theme", "openrouter"))
            await pilot.pause()
            await pilot.pause()
            assert ws.last_text != before          # repainted with the new palette
            assert theme_mod.active().muted in ws.last_text
        finally:
            theme_mod.set_active("ziro")  # _reset_active_palette also covers this


def test_terminal_title_defaults_to_ziro(monkeypatch):
    from ziro_cli.tui.app import ZiroTUI
    from ziro.state import threads_index as ti

    # Create a minimal mock that looks like ZiroTUI without Textual infrastructure
    class MockApp:
        def __init__(self):
            self.title = ""
            self.sub_title = ""
            self.runner = None

    app = MockApp()
    class _R: thread_id = "zzz"
    app.runner = _R()
    monkeypatch.setattr(ti, "load_index", lambda: {})   # no title yet
    # Bind the method to our mock object
    ZiroTUI._set_terminal_title(app)
    assert app.title == "ziro"


async def test_terminal_title_osc_written_to_driver(monkeypatch):
    """Textual never writes the OS terminal title itself, so we emit OSC 0 through
    the driver. Assert the escape actually reaches it."""
    from tests.test_tui import _FakeRunner
    from ziro_cli.tui.app import ZiroTUI

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        written: list[str] = []
        monkeypatch.setattr(app._driver, "write", written.append)
        app._set_terminal_title()
        assert any(w.startswith("\x1b]0;ziro") and w.endswith("\x07") for w in written), written
