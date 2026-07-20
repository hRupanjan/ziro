"""Tests for the portable theme system (``app/tui/theme.py``)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.tui.theme import (
    AMBER,
    BUILTIN_CARBON,
    BUILTIN_ZIRO,
    CARBON,
    STEEL,
    Palette,
    load_palette,
    to_rich_theme,
    to_textual_theme,
)
from ziro.core.paths import PROJECT_ROOT


# ---------------------------------------------------------------------------
# Task 1 — palette model + loader + converters
# ---------------------------------------------------------------------------


def test_builtin_ziro_stays_in_sync_with_the_web_brand_tokens():
    """The default TUI palette IS the landing-site palette. If either side drifts
    the product stops reading as one thing, so pin them to each other."""
    css = (PROJECT_ROOT / "apps" / "web" / "app" / "globals.css").read_text("utf-8")
    tokens = dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})", css))
    assert BUILTIN_ZIRO.primary.lower() == tokens["neon"]
    assert BUILTIN_ZIRO.secondary.lower() == tokens["neon-dim"]
    assert BUILTIN_ZIRO.background.lower() == tokens["ink"]
    assert BUILTIN_ZIRO.surface.lower() == tokens["ink-raised"]
    assert BUILTIN_ZIRO.panel.lower() == tokens["ink-line"]
    assert BUILTIN_ZIRO.foreground.lower() == tokens["bone"]
    assert BUILTIN_ZIRO.muted.lower() == tokens["muted"]


def test_bundled_ziro_yaml_matches_the_builtin():
    """The YAML copy exists so the shipped default is authorable like any other
    theme — it must not disagree with the in-code fallback."""
    from app.tui.theme import BUNDLED_THEMES

    assert load_palette(BUNDLED_THEMES / "ziro.yaml") == BUILTIN_ZIRO


def test_builtin_carbon_matches_the_shipped_palette():
    assert BUILTIN_CARBON.name == "carbon"
    assert BUILTIN_CARBON.primary == AMBER
    assert BUILTIN_CARBON.secondary == STEEL
    assert BUILTIN_CARBON.background == "#0E0F13"


def test_carbon_textual_theme_backcompat():
    assert CARBON.name == "ziro-carbon"
    assert CARBON.primary == AMBER
    assert to_textual_theme(BUILTIN_CARBON) is CARBON


def test_to_textual_theme_names_and_colors_a_palette():
    p = Palette(
        name="nordtest", label="Nord", background="#2E3440", surface="#3B4252",
        panel="#434C5E", foreground="#ECEFF4", primary="#88C0D0",
        secondary="#81A1C1", muted="#6B7280", error="#BF616A",
    )
    t = to_textual_theme(p)
    assert t.name == "ziro-nordtest"
    assert t.primary == "#88C0D0"
    assert t.background == "#2E3440"


def test_to_rich_theme_has_speaker_styles():
    rt = to_rich_theme(BUILTIN_CARBON)
    assert "you" in rt.styles
    assert "agent" in rt.styles
    assert "meta" in rt.styles


def test_load_palette_reads_a_yaml(tmp_path: Path):
    f = tmp_path / "dracula.yaml"
    f.write_text(
        "name: dracula\nlabel: Dracula\nbackground: '#282A36'\n"
        "surface: '#1E1F29'\npanel: '#21222C'\nforeground: '#F8F8F2'\n"
        "primary: '#FF79C6'\nsecondary: '#8BE9FD'\nmuted: '#6272A4'\n"
        "error: '#FF5555'\n",
        encoding="utf-8",
    )
    p = load_palette(f)
    assert p.name == "dracula"
    assert p.primary == "#FF79C6"


def test_load_palette_rejects_missing_slot(tmp_path: Path):
    f = tmp_path / "bad.yaml"
    f.write_text("name: bad\nlabel: Bad\nprimary: '#fff'\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_palette(f)


def test_bundled_theme_files_load():
    from app.tui.theme import BUNDLED_THEMES

    for name in ("carbon", "nord", "gruvbox"):
        p = load_palette(BUNDLED_THEMES / f"{name}.yaml")
        assert p.name == name


# ---------------------------------------------------------------------------
# Task 2 — discovery + active pointer + apply_theme
# ---------------------------------------------------------------------------


def test_discover_includes_bundled_and_skips_malformed(tmp_path, monkeypatch):
    import app.tui.theme as theme_mod

    (tmp_path / "themes").mkdir()
    (tmp_path / "themes" / "mine.yaml").write_text(
        "name: mine\nlabel: Mine\nbackground: '#000'\nsurface: '#111'\n"
        "panel: '#222'\nforeground: '#fff'\nprimary: '#f0f'\nsecondary: '#0ff'\n"
        "muted: '#888'\nerror: '#f00'\n", encoding="utf-8")
    (tmp_path / "themes" / "broken.yaml").write_text("name: broken\n", encoding="utf-8")
    monkeypatch.setattr(theme_mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(theme_mod, "HOME_THEMES", tmp_path / "nohome")

    palettes = theme_mod.discover_palettes()
    assert "carbon" in palettes
    assert "nord" in palettes
    assert "mine" in palettes
    assert "broken" not in palettes


def test_project_theme_overrides_bundled_by_name(tmp_path, monkeypatch):
    import app.tui.theme as theme_mod

    (tmp_path / "themes").mkdir()
    (tmp_path / "themes" / "carbon.yaml").write_text(
        "name: carbon\nlabel: Carbon X\nbackground: '#010101'\nsurface: '#111'\n"
        "panel: '#222'\nforeground: '#fff'\nprimary: '#abcdef'\nsecondary: '#0ff'\n"
        "muted: '#888'\nerror: '#f00'\n", encoding="utf-8")
    monkeypatch.setattr(theme_mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(theme_mod, "HOME_THEMES", tmp_path / "nohome")

    palettes = theme_mod.discover_palettes()
    assert palettes["carbon"].primary == "#abcdef"


def test_set_active_switches_and_unknown_raises():
    import app.tui.theme as theme_mod

    theme_mod.set_active("nord")
    assert theme_mod.active().name == "nord"
    assert theme_mod.active().primary == "#88C0D0"
    with pytest.raises(KeyError):
        theme_mod.set_active("does-not-exist")
    theme_mod.set_active("carbon")


def test_apply_theme_backcompat_registers_carbon():
    import app.tui.theme as theme_mod

    class _StubApp:
        def __init__(self):
            self.registered = None
            self.theme = "textual-dark"

        def register_theme(self, t):
            self.registered = t

    theme_mod.set_active("carbon")
    app = _StubApp()
    assert theme_mod.apply_theme(app) is True
    assert app.registered is theme_mod.CARBON
    assert app.theme == "ziro-carbon"


def test_apply_theme_named_switches_active():
    import app.tui.theme as theme_mod

    class _StubApp:
        def __init__(self):
            self.theme = ""

        def register_theme(self, t):
            pass

    app = _StubApp()
    assert theme_mod.apply_theme(app, "gruvbox") is True
    assert app.theme == "ziro-gruvbox"
    assert theme_mod.active().name == "gruvbox"
    theme_mod.set_active("carbon")


# ---------------------------------------------------------------------------
# Task 4 — widgets read the active palette (recolor on switch)
# ---------------------------------------------------------------------------


def test_sidepane_recolors_on_theme_switch():
    import app.tui.theme as theme_mod
    from app.tui.widgets import SidePane

    theme_mod.set_active("nord")
    try:
        pane = SidePane()
        pane.update_state([{"content": "doing", "status": "in_progress"}], [])
        assert "#88C0D0" in pane.last_text   # nord primary on the in-progress row
        assert "[~] doing" in pane.last_text  # vocabulary preserved
    finally:
        theme_mod.set_active("carbon")


# ---------------------------------------------------------------------------
# Startup theme-preference resolution (relocated from the deleted
# test_theme_command.py — this is persistence/precedence, not /theme dispatch)
# ---------------------------------------------------------------------------


def test_resolve_initial_theme_precedence(monkeypatch):
    import ziro.core.ui_prefs as ui_prefs
    from app.main import _resolve_initial_theme

    monkeypatch.setattr(ui_prefs, "get_theme_pref", lambda: "nord")
    assert _resolve_initial_theme("gruvbox") == "gruvbox"  # flag wins
    assert _resolve_initial_theme(None) == "nord"          # else saved pref

    monkeypatch.setattr(ui_prefs, "get_theme_pref", lambda: None)
    assert _resolve_initial_theme(None) == "ziro"          # else default
