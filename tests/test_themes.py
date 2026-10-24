"""Tests for the portable theme system (``ziro_cli/tui/theme.py``)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from ziro_cli.tui.theme import (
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


def test_builtin_ziro_shares_the_web_brand_identity():
    """Accent, page, and body text are the brand and must match the site exactly.
    The remaining slots are deliberately NOT pinned: a TUI needs more contrast
    steps than a web page (hairlines, panels, and three text weights all have to
    survive on one dark background), so it carries its own ramp."""
    css = (PROJECT_ROOT / "apps" / "web" / "app" / "globals.css").read_text("utf-8")
    tokens = dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})", css))
    assert BUILTIN_ZIRO.primary.lower() == tokens["neon"]
    assert BUILTIN_ZIRO.background.lower() == tokens["ink"]
    assert BUILTIN_ZIRO.surface.lower() == tokens["ink-raised"]
    assert BUILTIN_ZIRO.foreground.lower() == tokens["bone"]


def test_builtin_ziro_ramp_is_actually_distinguishable():
    """The first cut of this theme made primary and secondary two shades of the
    same neon, so speaker labels, hairlines, and headers all collapsed into one
    green wash. Hierarchy needs separation, so assert the ramp really descends and
    that only ONE slot carries the accent hue."""

    def luma(hex_: str) -> float:
        r, g, b = (int(hex_[i:i + 2], 16) for i in (1, 3, 5))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    def chroma(hex_: str) -> int:
        c = [int(hex_[i:i + 2], 16) for i in (1, 3, 5)]
        return max(c) - min(c)

    p = BUILTIN_ZIRO
    # Three text steps, each a clear step apart (not two near-identical greens).
    assert luma(p.foreground) > luma(p.secondary) > luma(p.muted)
    assert luma(p.foreground) - luma(p.secondary) > 40
    assert luma(p.secondary) - luma(p.muted) > 25
    # Three background steps, all far below the dimmest text.
    assert luma(p.surface) > luma(p.panel) > luma(p.background)
    assert luma(p.muted) - luma(p.surface) > 40
    # Exactly one saturated accent — the neutrals stay neutral.
    assert chroma(p.primary) > 100
    for slot in (p.foreground, p.secondary, p.muted, p.panel, p.background):
        assert chroma(slot) < 30


def test_bundled_ziro_yaml_matches_the_builtin():
    """The YAML copy exists so the shipped default is authorable like any other
    theme — it must not disagree with the in-code fallback."""
    from ziro_cli.tui.theme import BUNDLED_THEMES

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


def test_the_textual_theme_cache_follows_the_palette_content():
    """A plugin theme keeps its id across a reload, so the cache must be keyed
    by the COLOURS and not by the name: a reloaded theme must not keep the old
    ones."""
    from dataclasses import replace

    from ziro_cli.tui.theme import BUILTIN_ZIRO

    first = replace(BUILTIN_ZIRO, name="tp:ocean", primary="#00aaff")
    second = replace(first, primary="#ff7a45")

    t1 = to_textual_theme(first)
    t2 = to_textual_theme(second)
    assert t1 is not t2
    assert t2.primary == "#ff7a45"
    assert t2.name == "ziro-tp:ocean"
    # the same content still maps to the same object
    assert to_textual_theme(first) is t1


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
    from ziro_cli.tui.theme import BUNDLED_THEMES

    for name in ("carbon", "nord", "gruvbox"):
        p = load_palette(BUNDLED_THEMES / f"{name}.yaml")
        assert p.name == name


# ---------------------------------------------------------------------------
# Task 2 — discovery + active pointer + apply_theme
# ---------------------------------------------------------------------------


def test_discover_includes_bundled_and_skips_malformed(tmp_path, monkeypatch):
    import ziro_cli.tui.theme as theme_mod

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
    import ziro_cli.tui.theme as theme_mod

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
    import ziro_cli.tui.theme as theme_mod

    theme_mod.set_active("nord")
    assert theme_mod.active().name == "nord"
    assert theme_mod.active().primary == "#88C0D0"
    with pytest.raises(KeyError):
        theme_mod.set_active("does-not-exist")
    theme_mod.set_active("carbon")


def test_apply_theme_backcompat_registers_carbon():
    import ziro_cli.tui.theme as theme_mod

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
    import ziro_cli.tui.theme as theme_mod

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
    import ziro_cli.tui.theme as theme_mod
    from ziro_cli.tui.widgets import SidePane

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
    from ziro_cli.main import _resolve_initial_theme

    monkeypatch.setattr(ui_prefs, "get_theme_pref", lambda: "nord")
    assert _resolve_initial_theme("gruvbox") == "gruvbox"  # flag wins
    assert _resolve_initial_theme(None) == "nord"          # else saved pref

    monkeypatch.setattr(ui_prefs, "get_theme_pref", lambda: None)
    assert _resolve_initial_theme(None) == "ziro"          # else default
