"""Plugin-controlled strings never break Rich/Textual markup or reach the terminal raw."""

from __future__ import annotations

import io

from rich.console import Console

from tests.test_plugin_panel import _make_host, _patch_registry, make_submit

EVIL = "x[/dim]\x1b[2J[Context: y"


def _evil_plugin():
    from ziro.plugins.models import PluginComponent
    from ziro.plugins.models import Plugin

    return Plugin(
        id=f"acme/{EVIL}", name=EVIL, display_name=EVIL, version=EVIL, description=EVIL,
        enabled=True, components=[PluginComponent(kind="skill", name=EVIL, path="x")])


def _flat(widget) -> str:
    r = widget.render()
    return getattr(r, "plain", str(r))


async def test_panel_detail_and_info_modal(monkeypatch):
    from textual.widgets import DataTable, Static

    from ziro_cli.tui.plugin_panel import PluginInfoModal

    _patch_registry(monkeypatch, [_evil_plugin()])

    async def _apply(pid, enable):
        return None

    app = _make_host(_apply, make_submit([]), is_active=lambda pid: True)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#plugin-table", DataTable).focus()
        await pilot.pause()
        detail = _flat(app.screen.query_one("#plugin-detail", Static))
        assert "\x1b" not in detail and "x[/dim]" in detail
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, PluginInfoModal)
        for s in app.screen.query(Static):
            assert "\x1b" not in _flat(s)


def test_plugins_list_command(monkeypatch):
    from ziro.plugins import discovery

    from ziro_cli.commands.builtins import _render_plugin_list

    _patch = type("R", (), {"plugins": staticmethod(lambda: [_evil_plugin()])})
    monkeypatch.setattr(discovery, "get_registry", lambda: _patch)
    buf = io.StringIO()
    _render_plugin_list(Console(file=buf, force_terminal=False, width=200))
    assert "\x1b" not in buf.getvalue() and "x[/dim]" in buf.getvalue()


def test_ziro_plugin_list(monkeypatch, capsys):
    from ziro.plugins import discovery

    from ziro_cli.cli.plugin import run

    _patch = type("R", (), {"plugins": staticmethod(lambda: [_evil_plugin()])})
    monkeypatch.setattr(discovery, "get_registry", lambda: _patch)
    assert run(["list"]) == 0
    assert "\x1b" not in capsys.readouterr().out
