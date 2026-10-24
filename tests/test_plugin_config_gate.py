"""effective_active_ids gate filter matrix (plugin-config Task 4)."""
import pytest

import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry
from ziro.spec import PluginConfig


@pytest.fixture
def three_plugins(monkeypatch):
    """A registry with cc/alpha, cc/beta, other/gamma — all installed-on."""
    reg = PluginRegistry()
    for pid in ("cc/alpha", "cc/beta", "other/gamma"):
        reg.add(Plugin(id=pid, name=pid.split("/")[-1]))
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    monkeypatch.setattr(disc, "get_registry", lambda: reg)
    monkeypatch.setattr(disc, "load_enabled_state", lambda **_: {})
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {})
    return reg


def test_no_gate_is_todays_behavior(three_plugins):
    assert disc.effective_active_ids("t1") == {"cc/alpha", "cc/beta", "other/gamma"}


def test_gate_none_is_todays_behavior(three_plugins):
    assert disc.effective_active_ids("t1", gate=None) == {"cc/alpha", "cc/beta", "other/gamma"}


def test_unset_enabled_is_permissive(three_plugins):
    # A file that omits `enabled` (narrows via allow/deny only) → plugins on.
    gate = PluginConfig()
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha", "cc/beta", "other/gamma"}


def test_master_off_yields_empty(three_plugins):
    gate = PluginConfig(enabled=False)
    assert disc.effective_active_ids("t1", gate=gate) == set()


def test_allow_intersects(three_plugins):
    gate = PluginConfig(enabled=True, allow=("cc/alpha",))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha"}


def test_allow_supports_globs(three_plugins):
    gate = PluginConfig(enabled=True, allow=("cc/*",))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha", "cc/beta"}


def test_deny_subtracts(three_plugins):
    gate = PluginConfig(enabled=True, deny=("other/gamma",))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha", "cc/beta"}


def test_deny_wins_over_allow(three_plugins):
    gate = PluginConfig(enabled=True, allow=("cc/*",), deny=("cc/beta",))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha"}


def test_unknown_id_in_allow_is_ignored_silently(three_plugins):
    gate = PluginConfig(enabled=True, allow=("cc/alpha", "not/installed"))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha"}


def test_unknown_id_in_deny_is_ignored_silently(three_plugins):
    gate = PluginConfig(enabled=True, deny=("not/installed",))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha", "cc/beta", "other/gamma"}


def test_gate_cannot_be_widened_by_a_thread_override(three_plugins, monkeypatch):
    """A thread override turns a plugin ON, but the gate still denies it."""
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {"cc/beta": True})
    monkeypatch.setattr(disc, "load_enabled_state", lambda **_: {"cc/beta": False})
    gate = PluginConfig(enabled=True, allow=("cc/alpha",))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha"}


def test_thread_override_off_still_narrows_within_the_gate(three_plugins, monkeypatch):
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {"cc/alpha": False})
    gate = PluginConfig(enabled=True, allow=("cc/*",))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/beta"}


def test_configurable_carries_the_gate(three_plugins):
    cfg = {"thread_id": "t1", "plugin_gate": PluginConfig(enabled=True, allow=("cc/alpha",))}
    assert disc.active_ids_from_configurable(cfg) == {"cc/alpha"}


def test_configurable_without_gate_is_unchanged(three_plugins):
    assert disc.active_ids_from_configurable({"thread_id": "t1"}) == {
        "cc/alpha", "cc/beta", "other/gamma"}


def test_explicit_plugin_active_ids_short_circuits_the_gate(three_plugins):
    """A subagent inherits the parent's already-gated set; the gate is not re-applied
    (the parent could only ever have narrowed, never widened)."""
    cfg = {"thread_id": "t1", "plugin_active_ids": ["cc/beta"],
           "plugin_gate": PluginConfig(enabled=False)}
    assert disc.active_ids_from_configurable(cfg) == {"cc/beta"}


def test_apply_plugin_gate_is_pure():
    ids = {"a/one", "b/two"}
    out = disc.apply_plugin_gate(ids, PluginConfig(enabled=True, deny=("b/*",)))
    assert out == {"a/one"}
    assert ids == {"a/one", "b/two"}  # input not mutated
