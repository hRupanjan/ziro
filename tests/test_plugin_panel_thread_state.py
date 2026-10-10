from ziro_cli.tui.plugin_panel import PluginPanel


def test_panel_accepts_is_active_callable():
    async def _apply(pid, enable):
        return None
    async def _submit(coro):
        return await coro
    panel = PluginPanel(apply=_apply, submit=_submit, is_active=lambda pid: pid == "cc/on")
    assert panel._is_active("cc/on") is True
    assert panel._is_active("cc/off") is False
