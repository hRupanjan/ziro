"""PR 4 Task 13: the TUI plugin-config modal, the panel's `C` binding and the
pending route that opens the modal after a deferred `/plugins config`.

Offline via Textual's run_test() pilot: the plugin registry is stubbed, so no
disk, network or hot-load runs. The sensitive option is written through the
engine's store (the in-memory keyring the conftest installs), never to disk.
"""

from __future__ import annotations

import types
from pathlib import Path

import pytest

from ziro.plugins import discovery
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry
from ziro.plugins.user_config import get_values, parse_user_config

UC = {"TOKEN": {"type": "string", "title": "Token", "description": "d", "sensitive": True, "required": True},
      "NAME": {"type": "string", "title": "Name", "description": "d", "required": True}}


def _styles_path() -> str:
    import ziro_cli.tui.app as tui_app

    return str(Path(tui_app.__file__).with_name("styles.tcss"))


@pytest.fixture
def plugin():
    schema, _ = parse_user_config(UC)
    p = Plugin(id="mkt/lf", name="lf", user_config_schema=schema)
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    return p


def _host(screen):
    from textual.app import App, ComposeResult
    from textual.widgets import Static

    results = []

    class Host(App):
        CSS_PATH = _styles_path()

        def compose(self) -> ComposeResult:
            yield Static("host")

        def on_mount(self) -> None:
            self.push_screen(screen, callback=results.append)

    return Host(), results


async def test_modal_saves_values(plugin):
    from textual.widgets import Input

    from ziro_cli.tui.plugin_panel import PluginConfigModal

    app, results = _host(PluginConfigModal(plugin))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.screen.query_one("#ucfg-TOKEN", Input).password is True
        app.screen.query_one("#ucfg-TOKEN", Input).value = "sk-1"
        app.screen.query_one("#ucfg-NAME", Input).value = "n"
        await pilot.click("#ucfg-save")
        await app.workers.wait_for_complete()
        await pilot.pause()
    assert results == [True]
    assert get_values("mkt/lf", include_sensitive=True) == {"TOKEN": "sk-1", "NAME": "n"}


async def test_modal_requires_required_fields(plugin):
    from textual.widgets import Static

    from ziro_cli.tui.plugin_panel import PluginConfigModal

    app, results = _host(PluginConfigModal(plugin))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click("#ucfg-save")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "NAME is required" in str(app.screen.query_one("#ucfg-error", Static).content)
        assert results == []


async def test_modal_escape_cancels(plugin):
    from ziro_cli.tui.plugin_panel import PluginConfigModal

    app, results = _host(PluginConfigModal(plugin))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
    assert results == [False]


async def test_secret_never_reaches_disk_or_the_error_text(plugin, memory_keyring):
    """A sensitive value goes to the credential store only: never to config.json,
    never to the error line the modal renders."""
    from textual.widgets import Input, Static

    from ziro.plugins.user_config import _secret_name
    from ziro_cli.secrets_store import PLUGIN_KEYRING_SERVICE, KeyringPluginSecrets
    from ziro_cli.tui.plugin_panel import PluginConfigModal

    app, results = _host(PluginConfigModal(plugin))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#ucfg-TOKEN", Input).value = "sk-1"
        await pilot.click("#ucfg-save")
        await app.workers.wait_for_complete()
        await pilot.pause()
        error = str(app.screen.query_one("#ucfg-error", Static).content)
    assert results == []
    assert "sk-1" not in error
    assert memory_keyring.store[(PLUGIN_KEYRING_SERVICE, KeyringPluginSecrets._account(_secret_name("mkt/lf", "TOKEN")))] == "sk-1"
    from ziro.core.paths import resolve_user_root

    path = resolve_user_root() / "plugins" / "config.json"
    assert "sk-1" not in (path.read_text(encoding="utf-8") if path.exists() else "")


async def test_panel_c_opens_config(plugin):
    from ziro_cli.tui.plugin_panel import PluginConfigModal, PluginPanel

    async def _apply(pid, enable):
        return None

    async def _submit(coro):
        return await coro

    app, _ = _host(PluginPanel(apply=_apply, submit=_submit, is_active=lambda pid: True))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause()
        assert isinstance(app.screen, PluginConfigModal)


async def test_panel_configure_saves_and_notifies(plugin):
    """The panel's `C` opens the modal; a successful save calls ``on_configured``."""
    from textual.widgets import Input

    from ziro_cli.tui.plugin_panel import PluginPanel

    saved: list[bool] = []

    async def _apply(pid, enable):
        return None

    async def _submit(coro):
        return await coro

    app, _ = _host(PluginPanel(apply=_apply, submit=_submit, is_active=lambda pid: True,
                               on_configured=lambda: saved.append(True)))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause()
        app.screen.query_one("#ucfg-TOKEN", Input).value = "sk-1"
        app.screen.query_one("#ucfg-NAME", Input).value = "n"
        await pilot.click("#ucfg-save")
        await app.workers.wait_for_complete()
        await pilot.pause()
    assert saved == [True]
    assert get_values("mkt/lf", include_sensitive=True) == {"TOKEN": "sk-1", "NAME": "n"}


async def test_enable_opens_config_when_options_are_missing(plugin):
    """Enabling a plugin that still needs its options opens the modal."""
    from textual.widgets import DataTable

    from ziro_cli.tui.plugin_panel import PluginConfigModal, PluginPanel

    async def _apply(pid, enable):
        return None

    async def _submit(coro):
        return await coro

    app, _ = _host(PluginPanel(apply=_apply, submit=_submit, is_active=lambda pid: False))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#plugin-table", DataTable).focus()
        await pilot.press("e")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert isinstance(app.screen, PluginConfigModal)


async def test_enable_without_options_opens_no_config():
    """A plugin that declares no options never opens the modal."""
    from textual.widgets import DataTable

    from ziro_cli.tui.plugin_panel import PluginConfigModal, PluginPanel

    reg = PluginRegistry()
    reg.add(Plugin(id="mkt/plain", name="plain"))
    discovery._REGISTRY = reg

    async def _apply(pid, enable):
        return None

    async def _submit(coro):
        return await coro

    app, _ = _host(PluginPanel(apply=_apply, submit=_submit, is_active=lambda pid: False))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#plugin-table", DataTable).focus()
        await pilot.press("e")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert not isinstance(app.screen, PluginConfigModal)


async def test_modal_survives_an_unreadable_config_store(plugin):
    """An unreadable ``plugins/config.json`` (a directory here) must not kill the
    Textual app: the modal opens, shows the error and saves nothing."""
    from textual.widgets import Static

    from ziro.core.paths import resolve_user_root
    from ziro_cli.tui.plugin_panel import PluginConfigModal

    cfg = resolve_user_root() / "plugins" / "config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.mkdir(exist_ok=True)  # a directory: reading it raises OSError (EISDIR)

    app, results = _host(PluginConfigModal(plugin))
    async with app.run_test() as pilot:
        await pilot.pause()
        error = str(app.screen.query_one("#ucfg-error", Static).content)
        assert "plugin options could not be read" in error
        await pilot.click("#ucfg-save")
        await app.workers.wait_for_complete()
        await pilot.pause()
        error = str(app.screen.query_one("#ucfg-error", Static).content)
    assert results == []  # nothing was saved: the store could not be read
    assert "plugin options could not be read" in error


def test_pending_route_pushes_modal(plugin):
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.plugin_panel import PluginConfigModal

    pushed = []
    fake = types.SimpleNamespace(runner=types.SimpleNamespace(pending_plugin_config="mkt/lf"),
                                 push_screen=lambda s, callback=None: pushed.append(s),
                                 _plugin_config_saved=lambda: None)
    ZiroTUI._open_pending_plugin_config(fake)
    assert isinstance(pushed[0], PluginConfigModal) and fake.runner.pending_plugin_config is None
    ZiroTUI._open_pending_plugin_config(fake)
    assert len(pushed) == 1


def test_pending_route_saves_only_on_ok(plugin):
    """The modal's result decides: only a saved modal re-surfaces the plugin."""
    from ziro_cli.tui.app import ZiroTUI

    pushed: list[object] = []
    callbacks: list[object] = []
    saved: list[bool] = []

    def _push(screen, callback=None):
        pushed.append(screen)
        callbacks.append(callback)

    fake = types.SimpleNamespace(runner=types.SimpleNamespace(pending_plugin_config="mkt/lf"),
                                 push_screen=_push,
                                 _plugin_config_saved=lambda: saved.append(True))
    ZiroTUI._open_pending_plugin_config(fake)
    callbacks[0](False)
    assert saved == []
    callbacks[0](True)
    assert saved == [True]
