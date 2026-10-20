import json

import pytest

import ziro.plugins.cc_settings as ccs
import ziro.state.threads_index as ti
from ziro.plugins import discovery
from ziro.plugins.models import Plugin, PluginDependency
from ziro.plugins.registry import PluginRegistry
from ziro.spec import PluginConfig


def _reg(*plugins):
    reg = PluginRegistry()
    for p in plugins:
        reg.add(p)
    discovery._REGISTRY = reg


def _p(pid, *deps, on=True):
    return Plugin(id=pid, name=pid.split("/")[-1], default_enabled=on,
                  dependencies=[PluginDependency(name=d.split("@")[0], marketplace=(d.split("@") + [""])[1]) for d in deps])


@pytest.fixture(autouse=True)
def threads(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")


def _cc(tmp_path, monkeypatch, enabled):
    home = tmp_path / "cc"
    home.mkdir(exist_ok=True)
    (home / "settings.json").write_text(json.dumps({"enabledPlugins": enabled}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))


def test_default_enabled_false_is_off():
    _reg(_p("m/a", on=False), _p("m/b"))
    assert discovery.effective_active_ids(None) == {"m/b"}


def test_order_thread_global_cc_default(tmp_path, monkeypatch):
    _reg(_p("m/a", on=False), _p("m/b"), _p("m/c"))
    _cc(tmp_path, monkeypatch, {"a@m": True, "b@m": False, "c@m": False})
    discovery.set_enabled("m/c", True)
    assert discovery.effective_active_ids(None) == {"m/a", "m/c"}
    ti.set_thread_plugin("t1", "m/a", False)
    assert discovery.effective_active_ids("t1") == {"m/c"}


def test_project_enabled_plugins(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    (proj / ".claude" / "settings.json").write_text(json.dumps({"enabledPlugins": {"a@m": False}}), encoding="utf-8")
    monkeypatch.setattr(ccs, "default_project_dir", lambda: proj)
    _reg(_p("m/a"))
    assert discovery.effective_active_ids(None) == set()


def test_project_cannot_enable_uninstalled_or_beat_gate_or_user_disable(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    (proj / ".claude" / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"ghost@m": True, "a@m": True, "b@m": True}}), encoding="utf-8")
    monkeypatch.setattr(ccs, "default_project_dir", lambda: proj)
    _reg(_p("m/a", on=False), _p("m/b", on=False))
    discovery.set_enabled("m/b", False)
    assert discovery.effective_active_ids(None) == {"m/a"}  # ghost (not installed) is not added
    assert "m/b" not in discovery.effective_active_ids(None)
    assert discovery.effective_active_ids(None, gate=PluginConfig(deny=("m/a",))) == set()


def test_dependency_enabled_by_dependent():
    _reg(_p("m/a", "b"), _p("m/b", on=False))
    assert discovery.effective_active_ids(None) == {"m/a", "m/b"}


def test_dependency_in_other_marketplace():
    _reg(_p("m/a", "x@other"), _p("other/x", on=False))
    assert discovery.effective_active_ids(None) == {"m/a", "other/x"}


def test_missing_dep_keeps_dependents_off():
    _reg(_p("m/a", "b"), _p("m/b", "ghost"), _p("m/c"))
    assert discovery.effective_active_ids(None) == {"m/c"}


def test_gate_denying_dep_keeps_dependent_off():
    _reg(_p("m/a", "b"), _p("m/b"))
    assert discovery.effective_active_ids(None, gate=PluginConfig(deny=("m/b",))) == set()


def test_gate_still_wins_for_dependent():
    _reg(_p("m/a", "b"), _p("m/b"))
    assert discovery.effective_active_ids(None, gate=PluginConfig(deny=("m/a",))) == {"m/b"}


def test_cycle_is_fine():
    _reg(_p("m/a", "b"), _p("m/b", "a", on=False))
    assert discovery.effective_active_ids(None) == {"m/a", "m/b"}


def test_self_dependency_terminates():
    _reg(_p("m/a", "a"))
    assert discovery.effective_active_ids(None) == {"m/a"}


def test_deep_chain_terminates():
    n = 500
    _reg(*[_p(f"m/p{i}", f"p{i + 1}", on=i == 0) for i in range(n)], _p(f"m/p{n}", on=False))
    assert len(discovery.effective_active_ids(None)) == n + 1


def test_user_disabled_dependency_is_not_pulled_in(tmp_path, monkeypatch):
    _reg(_p("m/a", "b"), _p("m/b"), _p("m/c", "d"), _p("m/d"))
    discovery.set_enabled("m/b", False)
    ti.set_thread_plugin("t1", "m/d", False)
    assert discovery.effective_active_ids(None) == {"m/d", "m/c"}
    assert discovery.effective_active_ids("t1") == set()
    _cc(tmp_path, monkeypatch, {"d@m": False})
    assert "m/c" not in discovery.effective_active_ids(None)


def test_registry_stubs_without_new_fields(monkeypatch):
    import types

    monkeypatch.setattr(discovery, "_surface_plugins", lambda: [types.SimpleNamespace(id="x/y")])
    assert discovery.effective_active_ids(None) == {"x/y"}


def test_broken_cc_settings_does_not_raise(monkeypatch):
    def boom(_):
        raise RuntimeError("x")

    monkeypatch.setattr(ccs, "load_cc_settings", boom)
    _reg(_p("m/a"))
    assert discovery.effective_active_ids(None) == {"m/a"}


def test_discover_plugins_enabled_flag_and_missing_dep_note(tmp_path, monkeypatch):
    root = tmp_path / "plugins"
    for name, manifest in (("a", {"name": "a", "defaultEnabled": False}),
                           ("b", {"name": "b", "dependencies": ["ghost"]})):
        d = root / name / ".claude-plugin"
        d.mkdir(parents=True)
        (d / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    _cc(tmp_path, monkeypatch, {})
    found = {p.id: p for p in discovery.discover_plugins(
        native_roots=[root], claude_code_dir=tmp_path / "none", enabled_state={})}
    assert found["local/a"].enabled is False and found["local/b"].enabled is True
    assert "dependency ghost is not installed" in found["local/b"].import_errors
