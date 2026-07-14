import types

import app.tui.app as app_mod
from app.tui.messages import PluginsChanged


def test_refresh_posts_labels(monkeypatch):
    posted = []
    tui = object.__new__(app_mod.ZiroTUI)
    tui.runner = types.SimpleNamespace(thread_id="u_default_abcd1234")
    tui.post_message = lambda m: posted.append(m)
    monkeypatch.setattr("ziro.plugins.discovery.active_plugin_labels",
                        lambda tid: ["caveman", "ralph-loop"])
    tui._refresh_plugin_sidebar()
    assert len(posted) == 1
    assert isinstance(posted[0], PluginsChanged)
    assert posted[0].active_plugins == ["caveman", "ralph-loop"]


def test_refresh_no_runner_posts_empty(monkeypatch):
    posted = []
    tui = object.__new__(app_mod.ZiroTUI)
    tui.runner = None
    tui.post_message = lambda m: posted.append(m)
    tui._refresh_plugin_sidebar()
    assert posted[0].active_plugins == []


def test_run_registry_command_refreshes_sidebar_on_text_plugins_command():
    """Final review FIX 2: a TYPED ``/plugins enable <id>`` (or ``/plugin``,
    ``/reload-plugins``) runs through ``_run_registry_command`` — not the
    PluginPanel — so nothing refreshed the 'Active plugins' sidebar after it
    ran. Drive ``_run_registry_command`` directly with a fake plugins Command
    and assert it now calls ``_refresh_plugin_sidebar``."""
    import types

    from app.commands.registry import Command, CommandResult

    tui = object.__new__(app_mod.ZiroTUI)
    tui.runner = types.SimpleNamespace(
        pending_coro=None, pending_human=None, thread_id="u1_default_abcd1234",
    )
    tui.commands = None  # skip the prompt-macro re-surface block; irrelevant here

    refreshed = []
    tui._refresh_plugin_sidebar = lambda: refreshed.append(True)

    class _FakeLog:
        def write(self, *a, **k):
            pass

    cmd = Command(
        "plugins", "List plugins.", lambda session, arg, console: CommandResult(),
        aliases=("plugin",),
    )
    tui._run_registry_command(cmd, "enable some-plugin", _FakeLog())
    assert refreshed == [True]


def test_run_registry_command_skips_sidebar_refresh_for_unrelated_command():
    """Sanity check on the same seam: a non-plugins registry command (e.g.
    /capability) must NOT trigger the plugin-sidebar refresh — it's scoped to
    plugins/plugin/reload-plugins only."""
    import types

    from app.commands.registry import Command, CommandResult

    tui = object.__new__(app_mod.ZiroTUI)
    tui.runner = types.SimpleNamespace(
        pending_coro=None, pending_human=None, thread_id="u1_default_abcd1234",
    )
    tui.commands = None

    refreshed = []
    tui._refresh_plugin_sidebar = lambda: refreshed.append(True)

    class _FakeLog:
        def write(self, *a, **k):
            pass

    cmd = Command(
        "capability", "Manage capabilities.", lambda session, arg, console: CommandResult(),
    )
    tui._run_registry_command(cmd, "list", _FakeLog())
    assert refreshed == []
