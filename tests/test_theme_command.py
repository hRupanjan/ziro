"""``/theme`` as a dedicated command (D91).

The command lists every theme Ziro knows (built-in, bundled, project, home and
the plugin themes) and applies one. The names and the labels are plugin data,
so they are escaped: a theme name can never forge markup.
"""

from __future__ import annotations

import pytest
from rich.console import Console

from ziro.core import ui_prefs
from ziro.plugins import discovery
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


@pytest.fixture
def themed(tmp_path, monkeypatch):
    from ziro_cli.tui import theme
    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "ui_prefs.json")
    monkeypatch.setattr(theme, "_ACTIVE", theme.BUILTIN_ZIRO)
    d = tmp_path / "tp"
    (d / "themes").mkdir(parents=True)
    reg = PluginRegistry()
    # The accent clears the 3:1 UI bar of the light surface: the contrast guard
    # replaces an accent that does not (the modal title is painted with it).
    reg.add(Plugin(id="local/tp", name="tp", source=PluginSource(kind="local", locator=str(d)),
                   components=[PluginComponent(kind="theme", name="Ocean", path="themes/ocean.json",
                                               payload={"config": {"name": "Ocean", "base": "light",
                                                                   "overrides": {"claude": "#005f8f"}},
                                                        "origin": "default"})]))
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    return theme


def _run(arg: str) -> str:
    from ziro_cli.commands.builtins import register_builtins
    from ziro_cli.commands.registry import CommandRegistry
    r = CommandRegistry(); register_builtins(r)
    console = Console(record=True, width=120)
    cmd = r.get("theme")
    assert cmd is not None
    cmd.handler(None, arg, console)  # type: ignore[arg-type]
    return console.export_text()


def test_theme_is_a_command_again():
    from ziro_cli.commands.builtins import register_builtins
    from ziro_cli.commands.registry import RETIRED_COMMANDS, CommandRegistry
    r = CommandRegistry(); register_builtins(r)
    assert "theme" not in RETIRED_COMMANDS
    cmd = r.get("theme")
    assert cmd is not None and cmd.category == "config" and cmd.usage == "/theme [name]" and cmd.interactive_only


def test_bare_lists_builtin_and_plugin_themes(themed):
    out = _run("")
    assert "Themes (-> = active):" in out
    assert "-> ziro" in out and "carbon" in out and "tp:ocean  Ocean" in out
    assert [n for n, _ in themed.theme_choices()] == sorted(themed.discover_palettes())


def test_pick_applies_and_persists(themed):
    assert "Theme set to tp:ocean." in _run("tp:ocean")
    assert themed.active().name == "tp:ocean" and themed.active().dark is False      # base: light
    assert themed.active().primary == "#005f8f"
    assert ui_prefs.get_theme_pref() == "tp:ocean"


def test_unknown_theme_is_refused(themed):
    assert "Unknown theme: nope. Type /theme to list." in _run("nope")
    assert themed.active().name == "ziro" and ui_prefs.get_theme_pref() is None


# ---------------------------------------------------------------------------
# The plugin-controlled names are escaped
# ---------------------------------------------------------------------------


def _hostile_registry(monkeypatch, tmp_path):
    d = tmp_path / "evil"
    (d / "themes").mkdir(parents=True)
    reg = PluginRegistry()
    reg.add(Plugin(id="local/evil", name="evil", source=PluginSource(kind="local", locator=str(d)),
                   components=[PluginComponent(kind="theme", name="[bold]evil", path="themes/evil.json",
                                               payload={"config": {"name": "[bold]evil", "base": "dark",
                                                                   "overrides": {}},
                                                        "origin": "default"})]))
    monkeypatch.setattr(discovery, "_REGISTRY", reg)


def test_a_plugin_theme_name_can_never_forge_markup(tmp_path, monkeypatch):
    from ziro_cli.tui import theme

    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "ui_prefs.json")
    monkeypatch.setattr(theme, "_ACTIVE", theme.BUILTIN_ZIRO)
    _hostile_registry(monkeypatch, tmp_path)
    out = _run("")
    # the listing does not blow up and the name is printed as text
    assert "Themes (-> = active):" in out
    assert "[bold]evil" in out


def test_a_plugin_theme_label_can_never_forge_markup(tmp_path, monkeypatch):
    from ziro_cli.tui import theme

    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "ui_prefs.json")
    monkeypatch.setattr(theme, "_ACTIVE", theme.BUILTIN_ZIRO)
    _hostile_registry(monkeypatch, tmp_path)
    out = _run("evil:evil")
    assert "Theme set to evil:evil." in out


# ---------------------------------------------------------------------------
# The control characters (a plugin id segment is the plugin's own name)
# ---------------------------------------------------------------------------


def _escape_registry(monkeypatch, tmp_path):
    d = tmp_path / "evil"
    (d / "themes").mkdir(parents=True)
    reg = PluginRegistry()
    reg.add(Plugin(id="local/ev\x1b[31mil", name="ev\x1b[31mil",
                   source=PluginSource(kind="local", locator=str(d)),
                   components=[PluginComponent(kind="theme", name="Ocean", path="themes/ocean.json",
                                               payload={"config": {"name": "O\x1b[31mcean", "base": "dark",
                                                                   "overrides": {}},
                                                        "origin": "default"})]))
    monkeypatch.setattr(discovery, "_REGISTRY", reg)


def test_a_plugin_theme_name_with_an_escape_sequence_is_printed_inert(tmp_path, monkeypatch):
    """The theme id embeds the plugin's own id segment, and the label is the
    theme file's ``name``: both are plugin data. An escape sequence must never
    reach the terminal."""
    from ziro_cli.tui import theme

    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "ui_prefs.json")
    monkeypatch.setattr(theme, "_ACTIVE", theme.BUILTIN_ZIRO)
    _escape_registry(monkeypatch, tmp_path)
    out = _run("")
    assert "Themes (-> = active):" in out
    assert "\x1b" not in out
    assert "ev[31mil:ocean" in out


# ---------------------------------------------------------------------------
# ONE discovery: the list and the palette come from the same snapshot
# ---------------------------------------------------------------------------


def test_a_theme_that_vanishes_between_the_listing_and_the_apply_never_raises(themed, monkeypatch):
    """The palette is resolved from the SAME discovery as the list, so a theme
    that disappears in between (a plugin uninstalled, a tree edited, a trust
    record broken) can never raise a KeyError."""
    from ziro_cli.tui import theme as theme_mod

    real = theme_mod.discover_palettes
    calls = {"n": 0}

    def _vanishing() -> dict:
        calls["n"] += 1
        return real() if calls["n"] == 1 else {}

    monkeypatch.setattr(theme_mod, "discover_palettes", _vanishing)
    out = _run("tp:ocean")  # must not raise
    assert "Theme set to tp:ocean." in out


def test_a_theme_that_is_gone_prints_the_unknown_line(themed, monkeypatch):
    from ziro_cli.tui import theme as theme_mod

    monkeypatch.setattr(theme_mod, "discover_palettes", dict)
    out = _run("tp:ocean")
    assert "Unknown theme: tp:ocean. Type /theme to list." in out
    assert themed.active().name == "ziro"
