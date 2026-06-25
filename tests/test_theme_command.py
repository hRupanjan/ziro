"""Tests for the /theme slash-command + the startup theme resolver."""

from __future__ import annotations

from rich.console import Console

import app.tui.theme as theme_mod
from app.commands.builtins import register_builtins
from app.commands.registry import CommandRegistry


def test_theme_command_registered():
    reg = CommandRegistry()
    register_builtins(reg)
    names = {c.name for c in reg.all()}
    assert "theme" in names


def test_theme_command_switches_active(monkeypatch):
    import app.core.ui_prefs as ui_prefs

    monkeypatch.setattr(ui_prefs, "set_theme_pref", lambda n: None)

    reg = CommandRegistry()
    register_builtins(reg)
    console = Console(record=True)

    class _Sess:  # minimal stand-in for ChatSession (the handler ignores it)
        pass

    res = reg.dispatch("/theme nord", _Sess(), console)
    assert res.handled is True
    assert theme_mod.active().name == "nord"
    theme_mod.set_active("carbon")


def test_theme_command_unknown_does_not_switch(monkeypatch):
    import app.core.ui_prefs as ui_prefs

    monkeypatch.setattr(ui_prefs, "set_theme_pref", lambda n: None)
    theme_mod.set_active("carbon")

    reg = CommandRegistry()
    register_builtins(reg)
    console = Console(record=True)

    res = reg.dispatch("/theme bogus", object(), console)
    assert res.handled is True
    assert theme_mod.active().name == "carbon"  # unchanged


def test_resolve_initial_theme_precedence(monkeypatch):
    import app.core.ui_prefs as ui_prefs
    from app.main import _resolve_initial_theme

    monkeypatch.setattr(ui_prefs, "get_theme_pref", lambda: "nord")
    assert _resolve_initial_theme("gruvbox") == "gruvbox"  # flag wins
    assert _resolve_initial_theme(None) == "nord"          # else saved pref

    monkeypatch.setattr(ui_prefs, "get_theme_pref", lambda: None)
    assert _resolve_initial_theme(None) == "carbon"        # else default
