import types

import ziro_cli.tui.app as app_mod
from ziro_cli.tui.messages import PluginsChanged
from ziro_cli.tui.widgets import TranscriptLog, WorkingIndicator


class _FakeLog:
    def write(self, *a, **k):
        pass

    def clear(self, *a, **k):
        pass


async def _anoop(*a, **k):
    return None


async def _apassthrough(coro):
    return await coro


def test_refresh_posts_labels(monkeypatch):
    posted = []
    tui = object.__new__(app_mod.ZiroTUI)
    tui.runner = types.SimpleNamespace(thread_id="u_default_abcd1234")
    tui.post_message = lambda m: posted.append(m)
    monkeypatch.setattr("ziro.plugins.discovery.active_plugin_labels",
                        lambda tid, gate=None: ["caveman", "ralph-loop"])
    tui._refresh_plugin_sidebar()
    changed = [m for m in posted if isinstance(m, PluginsChanged)]
    assert len(changed) == 1
    assert changed[0].active_plugins == ["caveman", "ralph-loop"]
    assert [type(m).__name__ for m in posted] == ["PluginsChanged", "LspChanged"]   # the LSP badge follows


def test_refresh_passes_the_runners_plugin_gate(monkeypatch):
    """Task 7 additional requirement: the sidebar must resolve labels through the
    runner's plugin_gate, not the permissive gate=None default — otherwise a
    gate-denied plugin would still be listed as 'active' in the UI."""
    from ziro.spec import PluginConfig

    seen = {}
    tui = object.__new__(app_mod.ZiroTUI)
    gate = PluginConfig(enabled=True, deny=("cc/x",))
    tui.runner = types.SimpleNamespace(thread_id="t1", plugin_gate=gate)
    tui.post_message = lambda m: None

    def _fake(tid, gate=None):
        seen["tid"] = tid
        seen["gate"] = gate
        return []

    monkeypatch.setattr("ziro.plugins.discovery.active_plugin_labels", _fake)
    tui._refresh_plugin_sidebar()
    assert seen == {"tid": "t1", "gate": gate}


def test_refresh_no_runner_never_touches_plugin_gate():
    """A None runner must stay best-effort (no AttributeError reaching for
    plugin_gate on a None object)."""
    tui = object.__new__(app_mod.ZiroTUI)
    tui.runner = None
    posted = []
    tui.post_message = lambda m: posted.append(m)
    tui._refresh_plugin_sidebar()
    assert posted[0].active_plugins == []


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

    from ziro_cli.commands.registry import Command, CommandResult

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


def test_switch_worker_refreshes_sidebar():
    """A session switch (/agent, /model, /think, /user, thread resume) all run
    through ``_switch_worker``, which rebuilds the runner — and an /agent switch
    resolves a DIFFERENT plugin_gate (each agent has its own plugin_config.yaml,
    and an agent with no file surfaces none). Nothing refreshed the sidebar here,
    so the old agent's plugin list stayed on screen under the new agent."""
    import asyncio
    import types

    tui = object.__new__(app_mod.ZiroTUI)
    tui.runner = types.SimpleNamespace(thread_id="u1_researcher_abcd1234")
    tui._deferred_actions = []
    tui._busy = True

    refreshed = []
    tui._refresh_plugin_sidebar = lambda: refreshed.append(True)
    tui._refresh_footer = lambda: None
    tui._refresh_usage = _anoop
    tui._submit = _apassthrough

    widgets = {TranscriptLog: _FakeLog(), WorkingIndicator: types.SimpleNamespace(stop=lambda: None)}
    tui.query_one = lambda cls: widgets[cls]

    async def _switched() -> None:
        pass

    asyncio.run(tui._switch_worker(_switched(), "agent → researcher", clear=True))
    assert refreshed == [True]


def test_run_registry_command_skips_sidebar_refresh_for_unrelated_command():
    """Sanity check on the same seam: a non-plugins registry command (e.g.
    /capability) must NOT trigger the plugin-sidebar refresh — it's scoped to
    plugins/plugin/reload-plugins only."""
    import types

    from ziro_cli.commands.registry import Command, CommandResult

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
