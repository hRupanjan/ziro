"""Smoke tests for the themed REPL banner (``ziro_cli/main.py``)."""

from __future__ import annotations

from rich.console import Console

from ziro_cli.main import REPL_THEME, render_banner


def test_repl_theme_centralizes_the_palette():
    # The three named styles the prompts/banner use exist.
    assert "you" in REPL_THEME.styles
    assert "agent" in REPL_THEME.styles
    assert "meta" in REPL_THEME.styles


def test_render_banner_contains_wordmark_and_session_without_raising():
    banner = render_banner("researcher", "gpt-4o", "dev", "dev_researcher_abc123")
    # Render to a non-truecolor console buffer — must not raise and must carry the
    # wordmark + session facts.
    console = Console(theme=REPL_THEME, color_system="standard", record=True, width=80)
    console.print(banner)
    out = console.export_text()
    assert "ZIRO" in out
    assert "researcher" in out
    assert "gpt-4o" in out
    assert "dev_researcher_abc123" in out


def test_repl_never_leaves_the_resync_coroutine_unawaited():
    """#173: switch_thread queues a coroutine at startup; a Ctrl-C before any slash command
    must not leave it for the GC (a "never awaited" warning). Checked statically, like the
    exit drain: the rich REPL cannot be driven without a TTY."""
    import inspect

    from ziro_cli import main as main_mod

    source = inspect.getsource(main_mod.chat)
    switch = source.index("session.switch_thread(thread_id)")
    assert source.index("await coro", switch) < source.index("_producer", switch)  # drained at startup
    assert ".close()" in source[source.index("producer.cancel()"):source.index("Goodbye")]  # closed on teardown


def test_tui_resume_line_uses_the_same_quoted_home_as_plain_chat(tmp_path, monkeypatch, capsys):
    import shlex
    import sys
    from types import SimpleNamespace

    from ziro_cli import main
    from ziro_cli.tui import app

    home = tmp_path / "another home"
    monkeypatch.setenv("ZIRO_HOME", str(home))
    for name in ("_silence_console_logging", "_make_console_encoding_safe", "_install_lsp_process_hooks", "_start_import_prewarm"):
        monkeypatch.setattr(main, name, lambda: None)
    monkeypatch.setattr(app, "ZiroTUI", lambda **kw: SimpleNamespace(
        run=lambda: None, runner=SimpleNamespace(thread_id="abc123")))
    args = SimpleNamespace(user="dev", agent="default", thread=None, flavour=None)
    assert main._launch_tui(args)
    quoted = f'"{home}"' if sys.platform == "win32" else shlex.quote(str(home))
    assert capsys.readouterr().out.strip() == f"Resume:  ziro --home {quoted} --resume abc123"


def test_home_flag_uses_double_quotes_on_windows(tmp_path, monkeypatch):
    """cmd.exe passes single quotes on as part of the path."""
    import sys

    from ziro_cli import main

    home = tmp_path / "my home"
    monkeypatch.setenv("ZIRO_HOME", str(home))
    monkeypatch.setattr(sys, "platform", "win32")
    flag = main._home_flag()
    monkeypatch.undo()
    assert flag == f' --home "{home}"'
