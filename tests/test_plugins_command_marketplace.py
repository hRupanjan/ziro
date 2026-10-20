"""Task 14: the in-session `/plugins` surface for marketplaces, the panel key, the runner and notices."""
import json
import sys
import types

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401


class _Console:
    def __init__(self): self.lines = []
    def print(self, *a, **k): self.lines.append(" ".join(str(x) for x in a))
    def text(self): return "\n".join(self.lines)


def _session(**kw):
    return types.SimpleNamespace(thread_id="t1", pending_coro=None, pending_plugin_install=None,
                                 pending_plugin_command=None, pending_plugin_retrust=None,
                                 interactive=True, plugin_gate=None, **kw)


@pytest.fixture
def acme(plugin_env):
    from ziro.plugins import marketplace
    code = ("import json,pathlib;p=pathlib.Path('c');(p/'.claude-plugin').mkdir(parents=True);"
            "(p/'.claude-plugin'/'plugin.json').write_text(json.dumps({'name':'cmd'}))")
    d = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "tools", "source": "./plugins/tools"},
        {"name": "cmd", "source": {"source": "command", "command": [sys.executable, "-c", code]}}])
    plugin_tree(d / "plugins", "tools")
    marketplace.add_marketplace("acme", str(d))
    return d


def test_command_source_two_phase_confirm(acme):
    from ziro_cli.commands import builtins as b
    s, c = _session(), _Console()
    b._plugins(s, "install cmd@acme", c)
    assert s.pending_plugin_command is not None and "runs a command on this machine" in c.text()
    b._plugins(s, "confirm", c)                       # runs the approved command, stages, shows manifest
    assert s.pending_plugin_command is None and s.pending_plugin_install is not None
    b._plugins(s, "confirm", c)
    from ziro.plugins import installer
    assert "acme/cmd" in installer.list_installed()


def test_command_source_refused_when_not_interactive(acme):
    from ziro_cli.commands import builtins as b
    s, c = _session(), _Console()
    s.interactive = False
    b._plugins(s, "install cmd@acme", c)
    assert s.pending_plugin_command is None and "refused in non-interactive runs" in c.text()


def test_cancel_clears_pending_command(acme):
    from ziro_cli.commands import builtins as b
    s, c = _session(), _Console()
    b._plugins(s, "install cmd@acme", c)
    b._plugins(s, "cancel", c)
    assert s.pending_plugin_command is None


def test_marketplace_auto_update_command(acme):
    from ziro.plugins import marketplace
    from ziro_cli.commands import builtins as b
    b._plugins(_session(), "marketplace auto-update acme on", _Console())
    assert marketplace.list_marketplaces()["acme"]["auto_update"] is True


def test_run_turn_schedules_only_when_interactive(monkeypatch):
    from ziro.plugins import autoupdate
    calls = []
    monkeypatch.setattr(autoupdate, "schedule_auto_update", lambda *, interactive: calls.append(interactive))
    from ziro.runtime import runner as R
    src = __import__("inspect").getsource(R.TurnRunner.run_turn)
    assert "schedule_auto_update(interactive=True)" in src and "if self.interactive" in src


async def test_panel_toggles_marketplace_auto_update(acme, monkeypatch):
    from ziro.plugins import discovery, installer, marketplace
    installer.install_from_arg("tools@acme", consent=lambda m: "install")
    discovery.reload_registry(claude_code_dir=acme / "nocc")
    from textual.app import App
    from ziro_cli.tui.plugin_panel import PluginPanel

    async def _apply(pid, en): return None
    async def _submit(coro): return await coro

    class _A(App):
        def on_mount(self): self.push_screen(PluginPanel(_apply, _submit))

    async with _A().run_test() as pilot:
        await pilot.press("a")
        await pilot.pause()
    assert marketplace.list_marketplaces()["acme"]["auto_update"] is True


# --- beyond the plan: the musts carried from Tasks 9, 12 and 13 ------------------------------

def test_install_is_ledger_linked(acme):
    from ziro.plugins import installer
    from ziro_cli.commands import builtins as b
    s, c = _session(), _Console()
    b._plugins(s, "install tools@acme", c)
    b._plugins(s, "confirm", c)
    assert installer.list_installed()["acme/tools"]["marketplace"] == "acme"


def test_auto_update_refused_by_policy_is_not_armed(acme, monkeypatch):
    from ziro.plugins import marketplace
    from ziro_cli.commands import builtins as b
    monkeypatch.setattr(marketplace, "check_marketplace", lambda name, spec=None: "blocked by policy")
    c = _Console()
    b._plugins(_session(), "marketplace auto-update acme on", c)
    assert "blocked by policy" in c.text()
    assert "auto_update" not in marketplace.list_marketplaces()["acme"]


def test_auto_update_unknown_marketplace(acme):
    from ziro_cli.commands import builtins as b
    c = _Console()
    b._plugins(_session(), "marketplace auto-update nope on", c)
    assert "No such marketplace" in c.text()


def test_update_refreshes_after_policy_then_stages(acme):
    from ziro.plugins import installer, marketplace
    from ziro_cli.commands import builtins as b
    installer.install_from_arg("tools@acme", consent=lambda m: "install")
    calls = []
    real = marketplace.refresh
    marketplace.refresh = lambda name: calls.append(name) or real(name)
    try:
        s, c = _session(), _Console()
        b._plugins(s, "update tools@acme", c)       # the id form is normalized
    finally:
        marketplace.refresh = real
    assert calls == ["acme"]
    assert "unchanged: acme/tools" in c.text() and s.pending_plugin_install is None


def test_update_of_refused_marketplace_never_refreshes(acme, monkeypatch):
    from ziro.plugins import installer, marketplace
    from ziro_cli.commands import builtins as b
    installer.install_from_arg("tools@acme", consent=lambda m: "install")
    monkeypatch.setattr(marketplace, "check_marketplace", lambda name, spec=None: "blocked")
    monkeypatch.setattr(marketplace, "refresh", lambda name: pytest.fail("refreshed a refused marketplace"))
    c = _Console()
    b._plugins(_session(), "update acme/tools", c)
    assert "blocked" in c.text()


def test_pending_trust_shown_and_answered_by_retrust(acme):
    from ziro.core import trust
    from ziro.plugins import discovery, installer
    from ziro_cli.commands import builtins as b
    installer.install_from_arg("tools@acme", consent=lambda m: "install")
    installer._update_ledger(lambda d: installer._set_flag(d, "acme/tools", "pending_trust", True))
    discovery.reload_registry(claude_code_dir=acme / "nocc")
    s, c = _session(), _Console()
    b._plugins(s, "", c)
    assert "update pending trust" in c.text()
    b._plugins(s, "retrust acme/tools", c)
    assert s.pending_plugin_retrust == "acme/tools"
    assert installer.list_installed()["acme/tools"]["pending_trust"] is True   # nothing recorded yet
    b._plugins(s, "confirm", c)
    assert s.pending_plugin_retrust is None
    assert installer.list_installed()["acme/tools"]["pending_trust"] is False
    assert trust is not None


def test_retrust_refused_when_unattended(acme):
    from ziro.plugins import installer
    from ziro_cli.commands import builtins as b
    installer.install_from_arg("tools@acme", consent=lambda m: "install")
    s, c = _session(), _Console()
    s.interactive = False
    b._plugins(s, "retrust acme/tools", c)
    assert s.pending_plugin_retrust is None and "unattended" in c.text()


def test_hostile_marketplace_text_is_not_markup(acme):
    from ziro.plugins import installer
    from ziro_cli.commands import builtins as b
    installer.install_from_arg("tools@acme", consent=lambda m: "install")
    c = _Console()
    b._plugins(_session(), "update [red]x[/red]", c)
    assert "\\[red]x" in c.text()                    # escaped, never read as a style


def test_accept_refused_when_unattended(acme):
    from ziro_cli.commands import builtins as b
    s, c = _session(), _Console()
    s.interactive = False
    b._plugins(s, "marketplace accept", c)
    assert "unattended" in c.text()


async def test_panel_shows_pending_trust_and_auto_update_line(acme):
    from ziro.plugins import discovery, installer
    installer.install_from_arg("tools@acme", consent=lambda m: "install")
    installer._update_ledger(lambda d: installer._set_flag(d, "acme/tools", "pending_trust", True))
    discovery.reload_registry(claude_code_dir=acme / "nocc")
    from textual.app import App
    from textual.widgets import DataTable, Static
    from ziro_cli.tui.plugin_panel import PluginPanel

    async def _apply(pid, en): return None
    async def _submit(coro): return await coro

    class _A(App):
        def on_mount(self): self.push_screen(PluginPanel(_apply, _submit))

    async with _A().run_test() as pilot:
        await pilot.pause()
        table = pilot.app.screen.query_one("#plugin-table", DataTable)
        assert "update pending trust" in str(table.get_row_at(0)[4])
        assert str(pilot.app.screen.query_one("#plugin-detail", Static).render()).rstrip().endswith(
            "auto-update: off (acme)")


async def test_panel_key_a_is_a_noop_without_a_marketplace(plugin_env):
    from ziro.plugins import marketplace
    from textual.app import App
    from ziro_cli.tui.plugin_panel import PluginPanel

    async def _apply(pid, en): return None
    async def _submit(coro): return await coro

    class _A(App):
        def on_mount(self): self.push_screen(PluginPanel(_apply, _submit))

    async with _A().run_test() as pilot:
        await pilot.press("a")
        await pilot.pause()
    assert marketplace.list_marketplaces() == {}


async def test_tui_notices_become_markup_free_toasts(plugin_env, monkeypatch):
    from ziro.plugins import autoupdate, marketplace
    from ziro_cli.tui.app import ZiroTUI
    monkeypatch.setattr(marketplace, "session_start_notices", lambda pd, *, interactive: ["startup notice [x]"])
    autoupdate._NOTICES.append("Plugin updated: tools. Run /reload-plugins to apply")
    seen = []
    app = ZiroTUI()
    monkeypatch.setattr(app, "notify", lambda msg, **kw: seen.append((msg, kw)))
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._plugin_startup_notices()
        app._answer_committed = True
        app._finalize_turn(types.SimpleNamespace(reply=""))
    assert [m for m, _ in seen] == ["startup notice [x]", "Plugin updated: tools. Run /reload-plugins to apply"]
    assert all(kw.get("markup") is False for _, kw in seen)
