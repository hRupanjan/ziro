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
