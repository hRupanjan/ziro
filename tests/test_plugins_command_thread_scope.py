import types

import ziro_cli.commands.builtins as b
import ziro.plugins.discovery as disc
import ziro.state.threads_index as ti


class _Console:
    def __init__(self):
        self.lines = []
    def print(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))


def test_enable_writes_thread_override_not_global(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    # plugin exists in the registry
    monkeypatch.setattr(disc, "get_registry", lambda: types.SimpleNamespace(
        plugins=lambda: [types.SimpleNamespace(id="cc/ralph-loop")]))
    called_global = []
    monkeypatch.setattr(disc, "set_plugin_enabled",
                        lambda *a, **k: called_global.append(a))
    session = types.SimpleNamespace(thread_id="u_default_abcd1234", pending_coro=None)
    b._plugins(session, "enable cc/ralph-loop", _Console())
    assert ti.thread_plugin_overrides("u_default_abcd1234") == {"cc/ralph-loop": True}
    assert called_global == []  # global state untouched
    assert session.pending_coro is not None  # hot-load queued
