import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry


def _reg(*ids):
    reg = PluginRegistry()
    for pid in ids:
        reg.add(Plugin(id=pid, name=pid.rsplit("/", 1)[-1]))
    return reg


def _patch(monkeypatch, reg, global_state, overrides):
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    monkeypatch.setattr(disc, "load_enabled_state", lambda: dict(global_state))
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: dict(overrides))


def test_installed_default_on(monkeypatch):
    _patch(monkeypatch, _reg("cc/a", "cc/b"), {}, {})
    assert disc.effective_active_ids("t1") == {"cc/a", "cc/b"}


def test_global_default_off_excluded(monkeypatch):
    _patch(monkeypatch, _reg("cc/a", "cc/b"), {"cc/b": False}, {})
    assert disc.effective_active_ids("t1") == {"cc/a"}


def test_thread_override_wins_over_global(monkeypatch):
    # b globally off but turned ON in this thread; a globally on but turned OFF.
    _patch(monkeypatch, _reg("cc/a", "cc/b"), {"cc/b": False}, {"cc/b": True, "cc/a": False})
    assert disc.effective_active_ids("t1") == {"cc/b"}


def test_none_thread_falls_to_global(monkeypatch):
    _patch(monkeypatch, _reg("cc/a", "cc/b"), {"cc/a": False}, {"should": "be ignored"})
    # thread_plugin_overrides is only consulted for a real id; None → global only.
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {})
    assert disc.effective_active_ids(None) == {"cc/b"}


def test_active_ids_from_configurable_explicit_wins(monkeypatch):
    _patch(monkeypatch, _reg("cc/a", "cc/b"), {}, {})
    assert disc.active_ids_from_configurable({"plugin_active_ids": ["cc/a"]}) == {"cc/a"}


def test_active_ids_from_configurable_falls_to_thread(monkeypatch):
    _patch(monkeypatch, _reg("cc/a", "cc/b"), {"cc/b": False}, {})
    assert disc.active_ids_from_configurable({"thread_id": "t1"}) == {"cc/a"}


def test_active_plugin_labels_short_and_sorted(monkeypatch):
    _patch(monkeypatch, _reg("cc/ralph-loop", "mkt/caveman"), {"mkt/caveman": False}, {})
    assert disc.active_plugin_labels("t1") == ["ralph-loop"]
