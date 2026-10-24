"""The REPL restores the theme the user picked (D91).

The plugin registry only exists after the engine build, so a saved PLUGIN
theme (``<plugin>:<slug>``) cannot resolve when the REPL starts: the palette
is applied after the build - exactly like the TUI's ``attach_runner`` does -
and the "not available" note is only printed when the theme really is gone.

A plugin reload rebuilds the registry, so the REPL re-resolves the active
palette (a plugin theme's colours may have changed).
"""

from __future__ import annotations

import json

from rich.console import Console

from ziro.plugins import discovery
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def _plugin_theme(tmp_path, *, plugin_id="local/tp", name="tp", accent="#005f8f"):
    d = tmp_path / name
    (d / "themes").mkdir(parents=True, exist_ok=True)
    cfg = {"name": "Ocean", "base": "dark", "overrides": {"claude": accent}}
    (d / "themes" / "ocean.json").write_text(json.dumps(cfg), encoding="utf-8")
    return Plugin(
        id=plugin_id, name=name, source=PluginSource(kind="local", locator=str(d)),
        components=[PluginComponent(kind="theme", name="Ocean", path="themes/ocean.json",
                                    payload={"config": cfg, "origin": "default"})],
    )


def _registry(monkeypatch, plugin: Plugin) -> None:
    reg = PluginRegistry()
    reg.add(plugin)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)


def test_a_saved_plugin_theme_is_pending_before_the_engine_build(tmp_path, monkeypatch):
    """Without the registry the plugin theme cannot resolve: the REPL must not
    report it as unavailable yet."""
    from ziro_cli.main import _initial_theme_state
    from ziro_cli.tui import theme as theme_mod

    monkeypatch.setattr(theme_mod, "_ACTIVE", theme_mod.BUILTIN_ZIRO)
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    name, pending = _initial_theme_state("tp:ocean")
    assert name == "tp:ocean"
    assert pending is True
    assert theme_mod.active().name == "ziro"


def test_a_plugin_theme_resolves_once_the_registry_exists(tmp_path, monkeypatch):
    from ziro_cli.main import _initial_theme_state
    from ziro_cli.tui import theme as theme_mod

    monkeypatch.setattr(theme_mod, "_ACTIVE", theme_mod.BUILTIN_ZIRO)
    _registry(monkeypatch, _plugin_theme(tmp_path))
    name, pending = _initial_theme_state("tp:ocean")
    assert name == "tp:ocean"
    assert pending is False
    assert theme_mod.active().name == "tp:ocean"


def test_the_repl_applies_the_saved_plugin_theme_after_the_engine_build(tmp_path, monkeypatch):
    """The palette is applied after the build, and the user is NOT told the
    theme is unavailable (it is not: the plugin is installed)."""
    from ziro_cli.main import _apply_startup_theme
    from ziro_cli.tui import theme as theme_mod

    monkeypatch.setattr(theme_mod, "_ACTIVE", theme_mod.BUILTIN_ZIRO)
    _registry(monkeypatch, _plugin_theme(tmp_path))
    console = Console(record=True, width=120)
    assert _apply_startup_theme(console, "tp:ocean") is True
    assert theme_mod.active().name == "tp:ocean"
    assert "not available" not in console.export_text()


def test_a_theme_that_is_really_gone_is_reported(tmp_path, monkeypatch):
    """A saved theme whose plugin was removed (or a typo) falls back to the
    default, and the user is told why."""
    from ziro_cli.main import _apply_startup_theme
    from ziro_cli.tui import theme as theme_mod

    monkeypatch.setattr(theme_mod, "_ACTIVE", theme_mod.BUILTIN_ZIRO)
    _registry(monkeypatch, _plugin_theme(tmp_path))
    console = Console(record=True, width=120)
    assert _apply_startup_theme(console, "tp:gone") is False
    assert "is not available" in console.export_text()
    assert theme_mod.active().name == "ziro"


def test_the_repl_reapplies_the_theme_after_a_plugin_reload(tmp_path, monkeypatch):
    """A reload rebuilds the registry: the active palette is re-resolved, so a
    plugin theme whose colours changed is followed."""
    from ziro_cli.commands.builtins import _reapply_active_theme
    from ziro_cli.tui import theme as theme_mod

    monkeypatch.setattr(theme_mod, "_ACTIVE", theme_mod.BUILTIN_ZIRO)
    _registry(monkeypatch, _plugin_theme(tmp_path, accent="#00aaff"))
    theme_mod.set_active("tp:ocean")
    assert theme_mod.active().primary == "#00aaff"

    # The reload: a NEW registry whose theme file carries other colours.
    _registry(monkeypatch, _plugin_theme(tmp_path, accent="#ff7a45"))
    console = Console(record=True, width=120)
    _reapply_active_theme(console)
    assert theme_mod.active().primary == "#ff7a45"


def test_a_theme_that_is_gone_keeps_the_palette_the_user_had(tmp_path, monkeypatch):
    """A reload that dropped the plugin must not repaint the session."""
    from ziro_cli.commands.builtins import _reapply_active_theme
    from ziro_cli.tui import theme as theme_mod

    monkeypatch.setattr(theme_mod, "_ACTIVE", theme_mod.BUILTIN_ZIRO)
    _registry(monkeypatch, _plugin_theme(tmp_path))
    theme_mod.set_active("tp:ocean")
    monkeypatch.setattr(discovery, "_REGISTRY", PluginRegistry())
    console = Console(record=True, width=120)
    _reapply_active_theme(console)
    assert theme_mod.active().name == "tp:ocean"
