import asyncio
import types

import ziro_cli.commands.session as sess_mod
from ziro.tools.mcp_models import McpSelector


class _Mgr:
    def __init__(self):
        self.synced = None
    async def sync_servers(self, cfg):
        self.synced = cfg
        return ([], [])


def test_resync_passes_thread_active_ids(monkeypatch):
    captured = {}
    monkeypatch.setattr(sess_mod, "_ignore", None, raising=False)

    def _merge(cfg, *, headless=False, active_ids=None):
        captured["active_ids"] = active_ids
        return {"servers": {}}

    monkeypatch.setattr("ziro.plugins.discovery.merge_plugin_mcp_servers", _merge)
    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids",
                        lambda tid, gate=None: {"cc/x"})

    s = object.__new__(sess_mod.ChatSession)
    s.mcp_manager = _Mgr()
    s.profile = types.SimpleNamespace(load_mcp_config=lambda: McpSelector())
    s.thread_id = "u_default_abcd1234"
    s.interactive = True
    asyncio.run(s._resync_plugin_mcp())
    assert captured["active_ids"] == {"cc/x"}
    assert s.mcp_manager.synced == {"servers": {}}


def test_resync_noop_without_manager(monkeypatch):
    """No live McpManager (never built, or torn down) → cheap no-op: the merge is
    never even computed, and nothing raises."""
    called = {"merge": False}

    def _merge(cfg, *, headless=False, active_ids=None):
        called["merge"] = True
        return {"servers": {}}

    monkeypatch.setattr("ziro.plugins.discovery.merge_plugin_mcp_servers", _merge)
    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids",
                        lambda tid, gate=None: {"cc/x"})

    s = object.__new__(sess_mod.ChatSession)
    s.mcp_manager = None
    s.profile = types.SimpleNamespace(load_mcp_config=lambda: McpSelector())
    s.thread_id = "u_default_abcd1234"
    asyncio.run(s._resync_plugin_mcp())  # must not raise
    assert called["merge"] is False


def test_resync_swallows_sync_error(monkeypatch):
    """A failing sync_servers is best-effort — the error is swallowed so it never
    breaks the driver loop."""
    monkeypatch.setattr("ziro.plugins.discovery.merge_plugin_mcp_servers",
                        lambda cfg, *, headless=False, active_ids=None: {"servers": {}})
    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids",
                        lambda tid, gate=None: {"cc/x"})

    class _BoomMgr:
        async def sync_servers(self, cfg):
            raise RuntimeError("mcp down")

    s = object.__new__(sess_mod.ChatSession)
    s.mcp_manager = _BoomMgr()
    s.profile = types.SimpleNamespace(load_mcp_config=lambda: McpSelector())
    s.thread_id = "u_default_abcd1234"
    asyncio.run(s._resync_plugin_mcp())  # must return without raising


def test_resync_includes_catalog_servers(monkeypatch):
    """The REPL reconcile builds its server set like TurnRunner: catalog servers
    the agent enables are included, so a thread switch never drops them."""
    captured = {}

    def _merge(cfg, *, headless=False, active_ids=None):
        captured["cfg"] = cfg
        return cfg

    monkeypatch.setattr("ziro.plugins.discovery.merge_plugin_mcp_servers", _merge)
    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids", lambda tid, gate=None: set())
    monkeypatch.setattr(
        "ziro.tools.mcp_catalog.load_mcp_catalog", lambda: {"cat": {"transport": "sse", "url": "u"}}
    )

    s = object.__new__(sess_mod.ChatSession)
    s.mcp_manager = _Mgr()
    s.profile = types.SimpleNamespace(load_mcp_config=lambda: McpSelector(enable=["cat"]))
    s.thread_id = "u_default_abcd1234"
    s.interactive = True
    asyncio.run(s._resync_plugin_mcp())
    assert "cat" in captured["cfg"]["servers"]
