"""Track J: the TUI Plugin panel — list + inline enable/disable + info peek.

Offline via Textual's run_test() pilot. The plugin registry is stubbed
(monkeypatched) and ``apply`` is a recorder, so no disk/network/hot-load runs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _styles_path() -> str:
    import ziro_cli.tui.app as tui_app

    return str(Path(tui_app.__file__).with_name("styles.tcss"))


class _StubRegistry:
    def __init__(self, plugins: list):
        self._plugins = plugins

    def plugins(self) -> list:
        return self._plugins


def _plugin(pid="acme/foo", *, enabled=True, dangerous=False):
    from ziro.plugins.models import Grant, Plugin, PluginComponent

    comps = [PluginComponent(kind="skill", name="s", path="x")]
    if dangerous:
        comps.append(PluginComponent(kind="hook", name="h", path="y",
                                     grants=[Grant(kind="shell_exec")]))
    return Plugin(id=pid, name="Foo", version="1.0.0", enabled=enabled, components=comps)


def make_submit(record: list):
    async def _submit(coro: Any) -> Any:
        record.append(coro)
        return await coro
    return _submit


def _make_host(apply, submit, is_active=None):
    from textual.app import App, ComposeResult
    from textual.widgets import Static

    from ziro_cli.tui.plugin_panel import PluginPanel

    class Host(App):
        CSS_PATH = _styles_path()

        def compose(self) -> ComposeResult:
            yield Static("host")

        def on_mount(self) -> None:
            self.push_screen(PluginPanel(apply=apply, submit=submit, is_active=is_active))

    return Host()


def _patch_registry(monkeypatch, plugins):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "get_registry", lambda: _StubRegistry(plugins))


async def test_panel_lists_plugins(monkeypatch):
    from textual.widgets import DataTable

    _patch_registry(monkeypatch, [_plugin(enabled=True), _plugin("mp/bar", enabled=False)])

    async def _apply(pid, enable):  # unused here
        return None

    # Thread-effective state (not p.enabled) drives the on/off glyph.
    app = _make_host(_apply, make_submit([]), is_active=lambda pid: pid == "acme/foo")
    async with app.run_test() as pilot:
        await pilot.pause()
        table = app.screen.query_one("#plugin-table", DataTable)
        assert table.row_count == 2
        # the enabled/disabled glyphs render in the state column
        text = "".join(str(table.get_row_at(r)) for r in range(table.row_count))
        assert "on" in text and "off" in text


async def test_disable_calls_apply(monkeypatch):
    from textual.widgets import DataTable

    _patch_registry(monkeypatch, [_plugin("acme/foo", enabled=True)])
    calls: list = []

    async def _apply(pid, enable):
        calls.append((pid, enable))

    # Thread-effective state: active, so "d" (disable) should fire.
    app = _make_host(_apply, make_submit([]), is_active=lambda pid: True)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#plugin-table", DataTable).focus()
        await pilot.press("d")          # disable the selected (enabled) plugin
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert calls == [("acme/foo", False)]


async def test_enable_disabled_plugin(monkeypatch):
    from textual.widgets import DataTable

    _patch_registry(monkeypatch, [_plugin("mp/bar", enabled=False)])
    calls: list = []

    async def _apply(pid, enable):
        calls.append((pid, enable))

    # Thread-effective state: inactive, so "e" (enable) should fire.
    app = _make_host(_apply, make_submit([]), is_active=lambda pid: False)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#plugin-table", DataTable).focus()
        await pilot.press("e")          # enable the selected (disabled) plugin
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert calls == [("mp/bar", True)]


async def test_toggle_noop_when_already_in_state(monkeypatch):
    from textual.widgets import DataTable

    _patch_registry(monkeypatch, [_plugin("acme/foo", enabled=True)])
    calls: list = []

    async def _apply(pid, enable):
        calls.append((pid, enable))

    # Thread-effective state: already active, so "e" (enable) should no-op.
    app = _make_host(_apply, make_submit([]), is_active=lambda pid: True)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#plugin-table", DataTable).focus()
        await pilot.press("e")          # already enabled → no-op
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert calls == []


async def test_enter_opens_info_modal(monkeypatch):
    from textual.widgets import DataTable

    from ziro_cli.tui.plugin_panel import PluginInfoModal

    _patch_registry(monkeypatch, [_plugin("acme/foo", enabled=True, dangerous=True)])

    async def _apply(pid, enable):
        return None

    app = _make_host(_apply, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#plugin-table", DataTable).focus()
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, PluginInfoModal)


async def test_info_modal_shows_the_persona_line(monkeypatch):
    """The TUI shows the consent manifest, so it shows the persona it would take over."""
    from textual.widgets import Static

    from ziro.plugins.models import Plugin
    from ziro_cli.tui.plugin_panel import PluginInfoModal

    p = Plugin(id="acme/foo", name="Foo", version="1.0.0", enabled=True, components=[],
               settings={"agent": "rev"})
    _patch_registry(monkeypatch, [p])

    async def _apply(pid_, enable):
        return None

    app = _make_host(_apply, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.push_screen(PluginInfoModal(p))
        await pilot.pause()
        text = " ".join(str(w.content) for w in app.screen.query(Static))
        assert "Sets the agent persona: rev" in text


async def test_info_modal_survives_an_unreadable_config_store(monkeypatch):
    """An unreadable plugins/config.json must not crash the Textual app."""
    from textual.widgets import Static

    from ziro.plugins.models import Plugin
    from ziro.plugins.user_config import parse_user_config
    from ziro_cli.tui.plugin_panel import PluginInfoModal

    schema, _ = parse_user_config({"K": {"type": "string", "title": "t", "description": "d"}})
    p = Plugin(id="acme/foo", name="Foo", version="1.0.0", enabled=True, components=[],
               user_config_schema=schema)
    _patch_registry(monkeypatch, [p])

    from ziro.core.paths import resolve_user_root

    path = resolve_user_root() / "plugins" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    path.mkdir()

    async def _apply(pid_, enable):
        return None

    app = _make_host(_apply, make_submit([]))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.push_screen(PluginInfoModal(p))
        await pilot.pause()
        text = " ".join(str(w.content) for w in app.screen.query(Static))
        assert "plugin options could not be read" in text
