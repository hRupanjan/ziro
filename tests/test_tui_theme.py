"""Tests for the Carbon UI theme (``ziro_cli/tui/theme.py``) + header + restyles.

Offline + headless. The palette/theme assertions are pure; the header/app
assertions reuse the fake runner from ``tests/test_tui.py`` under Textual's
``run_test()`` harness (no LLM, no graph).
"""

from __future__ import annotations

from ziro_cli.tui.theme import (
    AMBER,
    BUILTIN_ZIRO,
    CARBON,
    ERROR,
    MUTED,
    STEEL,
    active,
    apply_theme,
    to_textual_theme,
)


# ---------------------------------------------------------------------------
# Task 1 — palette + theme + safe activation
# ---------------------------------------------------------------------------


def test_palette_constants_are_the_two_accents_plus_neutrals():
    assert AMBER == "#E8A33D"
    assert STEEL == "#6FA8C7"
    assert MUTED == "#6B7280"
    assert ERROR == "#C5524A"


def test_carbon_theme_identity_and_palette():
    assert CARBON.name == "ziro-carbon"
    assert CARBON.dark is True
    assert CARBON.primary == AMBER
    assert CARBON.secondary == STEEL
    assert CARBON.background == "#0E0F13"
    assert CARBON.surface == "#15171C"
    assert CARBON.panel == "#1B1E25"
    assert CARBON.foreground == "#D7D3CA"


def test_apply_theme_returns_false_and_never_raises_on_failure():
    class _Boom:
        def register_theme(self, *_a, **_k):
            raise RuntimeError("theme API changed")

    assert apply_theme(_Boom()) is False


def test_apply_theme_registers_and_activates_on_a_stub_app():
    class _StubApp:
        def __init__(self) -> None:
            self.registered = None
            self.theme = "textual-dark"

        def register_theme(self, theme) -> None:
            self.registered = theme

    app = _StubApp()
    assert apply_theme(app) is True
    # No name ⇒ the current active palette, i.e. the shipped default.
    assert app.registered is to_textual_theme(BUILTIN_ZIRO)
    assert app.theme == "ziro-ziro"


# ---------------------------------------------------------------------------
# Task 2 — header bar + theme activation on mount
# ---------------------------------------------------------------------------


async def test_header_bar_renders_wordmark_and_session():
    from ziro_cli.tui.widgets import HeaderBar

    hb = HeaderBar()
    hb.set_session(agent="researcher", model="gpt-4o")
    # Two-stage header: HeaderBar (upper-right) carries the agent; the ZIRO wordmark +
    # version live in HeaderBrand, the model in the footer.
    assert "researcher" in hb.last_text
    assert "ZIRO" not in hb.last_text
    assert "gpt-4o" not in hb.last_text


async def test_app_mounts_header_and_activates_default_theme():
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.widgets import HeaderBar
    from tests.test_tui import _FakeRunner

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        from ziro_cli.tui.widgets import HeaderBrand
        header = app.query_one(HeaderBar)
        brand = app.query_one(HeaderBrand)
        assert "ZIRO" in brand.last_text           # wordmark in the brand cell
        assert "fake" in header.last_text          # agent id from the fake profile
        assert app.theme == "ziro-ziro"       # default theme activated on mount


# ---------------------------------------------------------------------------
# Task 3 — colored marks + speaker labels
# ---------------------------------------------------------------------------


def test_sidepane_marks_are_colored_but_vocabulary_preserved():
    from ziro_cli.tui.widgets import SidePane

    pane = SidePane()
    pane.update_state(
        [
            {"content": "pend", "status": "pending"},
            {"content": "doing", "status": "in_progress"},
            {"content": "finished", "status": "done"},
        ],
        ["rag:search_rag"],
    )
    text = pane.last_text
    # canonical marks still present (bug-63 guard) ...
    assert "[~] doing" in text
    assert "[✓] finished" in text
    assert "[ ] pend" in text
    # ... and the in-progress mark now carries the active palette's primary accent.
    assert active().primary in text
    # section headers use the secondary accent.
    assert active().secondary in text


async def test_tui_theme_command_applies_the_palette(monkeypatch):
    """/theme is a command again (D91): a name applies the palette live and
    persists it. The retired redirect hint is gone; live theme changes also
    go through /settings → theme (which posts ThemeChanged; see
    test_settings_theme_edit_posts_theme_changed in test_tui.py)."""
    import ziro.core.ui_prefs as ui_prefs
    import ziro_cli.tui.theme as theme_mod
    from ziro_cli.tui.app import ZiroTUI
    from tests.test_tui import _FakeRunner, _transcript_text

    saved: dict = {}
    monkeypatch.setattr(ui_prefs, "set_theme_pref", lambda n: saved.update(theme=n))

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        handled = await app._handle_command("/theme nord")
        assert handled is True
        await pilot.pause()
        assert app.theme == "ziro-nord"              # the live switch happened
        assert theme_mod.active().name == "nord"      # active palette switched
        assert saved == {"theme": "nord"}             # and it was persisted
        assert "moved into /settings" not in _transcript_text(app)
    theme_mod.set_active("ziro")


async def test_tui_initial_theme_applied_on_mount():
    import ziro_cli.tui.theme as theme_mod
    from ziro_cli.tui.app import ZiroTUI
    from tests.test_tui import _FakeRunner

    app = ZiroTUI(_FakeRunner(), initial_theme="gruvbox")
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.theme == "ziro-gruvbox"
    theme_mod.set_active("ziro")  # _reset_active_palette also covers this


async def test_the_tui_follows_a_plugin_theme_that_changed(tmp_path, monkeypatch):
    """D91: a plugin reload rebuilds the registry, so a plugin theme's palette
    is replaced. The TUI repaints with the new colours (the Textual theme
    cache is keyed by the palette's CONTENT)."""
    import ziro_cli.tui.theme as theme_mod
    from ziro_cli.tui.app import ZiroTUI
    from tests.test_repl_theme import _plugin_theme, _registry
    from tests.test_tui import _FakeRunner

    monkeypatch.setattr(theme_mod, "_ACTIVE", theme_mod.BUILTIN_ZIRO)
    _registry(monkeypatch, _plugin_theme(tmp_path, accent="#00aaff"))
    theme_mod.set_active("tp:ocean")
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        # The reload: a NEW registry whose theme file carries other colours.
        _registry(monkeypatch, _plugin_theme(tmp_path, accent="#ff7a45"))
        app._reapply_theme()
        await pilot.pause()
        assert theme_mod.active().primary == "#ff7a45"
        assert app.current_theme.primary == "#ff7a45"
    theme_mod.set_active("ziro")


def test_transcript_labels_import_the_accents():
    # RichLog has no clean post-write string; the meaningful color assertion lives
    # in SidePane (above). Here we only guarantee the constants the labels use are
    # importable and the methods run without raising.
    from ziro_cli.tui.widgets import TranscriptLog

    log = TranscriptLog()
    log.add_user("hello")
    log.add_agent("hi back")
    assert AMBER and STEEL  # constants importable; label colors verified manually


def test_themed_markdown_draws_code_in_the_palette_not_rich_defaults():
    """Rich's defaults drew inline code cyan on black and code blocks on Monokai's
    background: black boxes on a light theme. Chat, the plan modal, the REPL and the
    skills popup all render through ThemedMarkdown."""
    from rich.color import Color
    from rich.console import Console

    from ziro_cli.tui.cc_theme import LIGHT_BASE
    from ziro_cli.tui.theme import BUILTIN_ZIRO, ThemedMarkdown

    for p in (BUILTIN_ZIRO, LIGHT_BASE):
        console = Console(width=60, color_system="truecolor", force_terminal=True)
        md = ThemedMarkdown("Run `uv sync`.\n\n```python\nprint('hi')\n```", p)
        segs = {s.text.strip(): s.style for line in console.render_lines(md, console.options)
                for s in line if s.text.strip() and s.style}
        surface = Color.parse(p.surface)
        assert segs["uv sync"].bgcolor == surface
        assert segs["uv sync"].color == Color.parse(p.foreground)
        assert segs["print"].bgcolor == surface  # the code block's own background
        assert console.get_style("markdown.code") != segs["uv sync"]  # theme popped after render
