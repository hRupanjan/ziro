from pathlib import Path

import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def _plugin_with_agent(tmp_path, pid, agent_name):
    root = tmp_path / pid.replace("/", "_")
    (root / "agents").mkdir(parents=True)
    (root / "agents" / f"{agent_name}.md").write_text("# body", encoding="utf-8")
    return Plugin(
        id=pid, name=pid.rsplit("/", 1)[-1],
        source=PluginSource(kind="local", locator=str(root)),
        components=[PluginComponent(kind="agent", name=agent_name,
                                    path=f"agents/{agent_name}.md")],
    )


def test_owners_map_and_union(tmp_path, monkeypatch):
    p = _plugin_with_agent(tmp_path, "cc/caveman", "cs-caveman-mode")
    p.enabled = False  # globally off, still surfaced (union)
    reg = PluginRegistry()
    reg.add(p)
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    specs = disc.enabled_plugin_agent_specs()
    assert any(sid == "caveman:cs-caveman-mode" for sid, _ in specs)
    assert disc.plugin_subagent_owners() == {"caveman:cs-caveman-mode": "cc/caveman"}
