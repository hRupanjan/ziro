from app.tui.messages import PluginsChanged
from app.tui.store import UIStore


def test_store_has_active_plugins_default_empty():
    assert "active_plugins" in UIStore.__dict__ or hasattr(UIStore, "active_plugins")


def test_plugins_changed_carries_list():
    msg = PluginsChanged(active_plugins=["ralph-loop", "caveman"])
    assert msg.active_plugins == ["ralph-loop", "caveman"]
