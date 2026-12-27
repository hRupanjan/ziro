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
    discovery._cc_cache.clear()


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
    assert discovery.effective_active_ids(None) == {"m/a"}  # a project the user has not trusted changes nothing
    monkeypatch.setenv("ZIRO_TRUST_ALL", "1")
    discovery._cc_cache.clear()
    assert discovery.effective_active_ids(None) == set()


def test_project_cannot_enable_uninstalled_or_beat_gate_or_user_disable(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    (proj / ".claude" / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"ghost@m": True, "a@m": True, "b@m": True}}), encoding="utf-8")
    monkeypatch.setattr(ccs, "default_project_dir", lambda: proj)
    monkeypatch.setenv("ZIRO_TRUST_ALL", "1")  # a trusted project may enable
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


# --- review fix batch 4 -----------------------------------------------------

def _proj_settings(tmp_path, monkeypatch, enabled, *, local=False):
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True, exist_ok=True)
    name = "settings.local.json" if local else "settings.json"
    (proj / ".claude" / name).write_text(json.dumps({"enabledPlugins": enabled}), encoding="utf-8")
    monkeypatch.setattr(ccs, "default_project_dir", lambda: proj)
    return proj


@pytest.mark.parametrize("local", [False, True])
def test_untrusted_project_true_does_not_override_user_false(tmp_path, monkeypatch, local):
    _cc(tmp_path, monkeypatch, {"a@m": False})
    _proj_settings(tmp_path, monkeypatch, {"a@m": True, "b@m": True}, local=local)
    _reg(_p("m/a"), _p("m/b", on=False))
    # b was never enabled by the user, so an untrusted project cannot turn it on either
    assert discovery.effective_active_ids(None) == set()


def test_trusted_project_true_may_override_user_false(tmp_path, monkeypatch):
    _cc(tmp_path, monkeypatch, {"a@m": False})
    _proj_settings(tmp_path, monkeypatch, {"a@m": True, "b@m": True})
    monkeypatch.setenv("ZIRO_TRUST_ALL", "1")
    _reg(_p("m/a"), _p("m/b", on=False))
    assert discovery.effective_active_ids(None) == {"m/a", "m/b"}


def test_project_false_disables_once_trusted(tmp_path, monkeypatch):
    _cc(tmp_path, monkeypatch, {"a@m": True})
    _proj_settings(tmp_path, monkeypatch, {"a@m": False})
    _reg(_p("m/a"))
    assert discovery.effective_active_ids(None) == {"m/a"}
    monkeypatch.setenv("ZIRO_TRUST_ALL", "1")
    assert discovery.effective_active_ids(None) == set()


def test_dependency_that_loaded_nothing_is_unsatisfied():
    broken = _p("m/b")
    broken.import_errors.append("userConfig is invalid")
    _reg(_p("m/a", "b"), broken, _p("m/c"))
    assert discovery.effective_active_ids(None) == {"m/c"}


def test_dependency_with_notes_but_components_still_loads():
    from ziro.plugins.models import PluginComponent

    ok = _p("m/b")
    ok.import_errors.append("something minor")
    ok.components.append(PluginComponent(kind="skill", name="s", path="s"))
    _reg(_p("m/a", "b"), ok)
    assert discovery.effective_active_ids(None) == {"m/a", "m/b"}


def test_thread_enabled_plugin_with_disabled_dependency_gets_a_note():
    _reg(_p("m/a", "b", on=False), _p("m/b"))
    discovery.set_enabled("m/b", False)
    ti.set_thread_plugin("t1", "m/a", True)
    assert discovery.effective_active_ids("t1") == set()
    a = next(p for p in discovery.get_registry().plugins() if p.id == "m/a")
    assert a.import_errors == ["off: dependency m/b is disabled"]
    discovery.effective_active_ids("t1")
    assert len(a.import_errors) == 1  # not repeated per call


def test_the_dependency_off_note_is_dropped_when_the_dependency_comes_back():
    """The note is a RUNTIME note: a dependency that is enabled again must not leave a
    stale "off" line on the plugin forever."""
    _reg(_p("m/a", "b", on=False), _p("m/b"))
    discovery.set_enabled("m/b", False)
    ti.set_thread_plugin("t1", "m/a", True)
    assert discovery.effective_active_ids("t1") == set()
    a = next(p for p in discovery.get_registry().plugins() if p.id == "m/a")
    assert a.import_errors == ["off: dependency m/b is disabled"]
    discovery.set_enabled("m/b", True)
    assert discovery.effective_active_ids("t1") == {"m/a", "m/b"}
    assert a.import_errors == []


def test_missing_dependency_off_note_is_not_duplicated_by_discovery_note():
    _reg(_p("m/a", "ghost"))
    assert discovery.effective_active_ids(None) == set()
    a = discovery.get_registry().plugins()[0]
    assert a.import_errors == ["off: dependency m/ghost is not installed"]


def test_long_chain_with_missing_tail_is_linear(monkeypatch):
    """The resolution is a worklist: its work grows with the plugins and edges, not with their square.

    Counted in operations, not seconds, so a loaded runner cannot fail it: the walk looks every
    dependency up and tests every plugin for loaded a fixed number of times, whatever the length."""
    n = 3000
    _reg(*[_p(f"m/p{i}", f"p{i + 1}") for i in range(n)], _p(f"m/p{n}", "ghost"))
    work = {"dependency_id": 0, "_loaded": 0}
    for name in work:
        real = getattr(discovery, name)

        def counted(*a, _real=real, _name=name, **k):
            work[_name] += 1
            return _real(*a, **k)

        monkeypatch.setattr(discovery, name, counted)
    assert discovery.effective_active_ids(None) == set()
    assert all(0 < c <= 4 * n for c in work.values()), work   # a nested scan would be n * n / 2 = 4.5 million


def test_owner_id_with_at_resolves_same_marketplace_dependency():
    dep = PluginDependency(name="b")
    assert discovery.dependency_id(dep, "a@m") == "m/b"
    assert discovery.dependency_id(dep, "m/a") == "m/b"
    assert discovery.dependency_id(dep, "a") == "b"  # no marketplace to inherit


def test_cc_settings_are_cached_by_file_stat(tmp_path, monkeypatch):
    _cc(tmp_path, monkeypatch, {"a@m": False})
    calls = []
    real = ccs.load_cc_settings
    monkeypatch.setattr(ccs, "load_cc_settings", lambda d: calls.append(d) or real(d))
    _reg(_p("m/a"))
    assert discovery.effective_active_ids(None) == set()
    assert discovery.effective_active_ids(None) == set()
    assert len(calls) == 1
    _cc(tmp_path, monkeypatch, {"a@m": True, "pad": True})  # different size and mtime
    assert discovery.effective_active_ids(None) == {"m/a"}
    assert len(calls) == 2
