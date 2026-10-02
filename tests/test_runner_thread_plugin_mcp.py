import asyncio
import types

import ziro.runtime.runner as runner_mod
from ziro.tools.mcp_models import McpSelector


class _Mgr:
    def __init__(self):
        self.synced = None
    async def sync_servers(self, cfg):
        self.synced = cfg
        return ([], [])


def test_runner_resync_uses_thread_active_ids(monkeypatch):
    captured = {}

    def _merge(cfg, *, headless=False, active_ids=None):
        captured["active_ids"] = active_ids
        return {"servers": {}}

    monkeypatch.setattr("ziro.plugins.discovery.merge_plugin_mcp_servers", _merge)
    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids",
                        lambda tid, gate=None: {"cc/y"})
    r = object.__new__(runner_mod.TurnRunner)
    r.mcp_manager = _Mgr()
    r.profile = types.SimpleNamespace(load_mcp_config=lambda: McpSelector())
    r.thread_id = "u_default_abcd1234"
    r.interactive = True
    asyncio.run(r._resync_plugin_mcp())
    assert captured["active_ids"] == {"cc/y"}
