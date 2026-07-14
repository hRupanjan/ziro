import asyncio
import types

import app.commands.session as sess_mod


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
                        lambda tid: {"cc/x"})

    s = object.__new__(sess_mod.ChatSession)
    s.mcp_manager = _Mgr()
    s.profile = types.SimpleNamespace(load_mcp_config=lambda: {})
    s.thread_id = "u_default_abcd1234"
    s.interactive = True
    asyncio.run(s._resync_plugin_mcp())
    assert captured["active_ids"] == {"cc/x"}
    assert s.mcp_manager.synced == {"servers": {}}
