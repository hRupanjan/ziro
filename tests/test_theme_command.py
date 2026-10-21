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
    reg.add(Plugin(id="local/tp", name="tp", source=PluginSource(kind="local", locator=str(d)),
                   components=[PluginComponent(kind="theme", name="Ocean", path="themes/ocean.json",
                                               payload={"config": {"name": "Ocean", "base": "light",
                                                                   "overrides": {"claude": "#00aaff"}},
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
    assert themed.active().primary == "#00aaff"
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
