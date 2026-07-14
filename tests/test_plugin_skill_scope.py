import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin, PluginSource
from ziro.plugins.registry import PluginRegistry


def _plugin_with_skill(tmp_path, pid, skill_name):
    root = tmp_path / pid.replace("/", "_")
    (root / "skills" / skill_name).mkdir(parents=True)
    return Plugin(id=pid, name=pid.rsplit("/", 1)[-1],
                  source=PluginSource(kind="local", locator=str(root)))


def test_plugin_skill_owners_maps_name_to_id(tmp_path, monkeypatch):
    reg = PluginRegistry()
    reg.add(_plugin_with_skill(tmp_path, "cc/ralph-loop", "ralph-loop"))
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    assert disc.plugin_skill_owners() == {"ralph-loop": "cc/ralph-loop"}


def test_skill_roots_include_globally_off_plugin(tmp_path, monkeypatch):
    # union: a globally-off plugin's skill dir is still a root (gated at search time).
    p = _plugin_with_skill(tmp_path, "cc/off", "off-skill")
    p.enabled = False
    reg = PluginRegistry()
    reg.add(p)
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    roots = [str(r) for r in disc.enabled_plugin_skill_roots()]
    assert any("off" in r for r in roots)
