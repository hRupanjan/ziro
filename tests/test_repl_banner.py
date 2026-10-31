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
