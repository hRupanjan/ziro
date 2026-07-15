import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def _mcp_plugin(tmp_path, pid):
    root = tmp_path / pid.replace("/", "_")
    root.mkdir(parents=True)
    return Plugin(
        id=pid, name=pid.rsplit("/", 1)[-1],
        source=PluginSource(kind="local", locator=str(root)),
        components=[PluginComponent(
            kind="mcp_server", name="srv", path=".mcp.json",
            payload={"config": {"url": "https://example.test/mcp"}})],
    )


def test_active_ids_filters_servers(tmp_path, monkeypatch):
    reg = PluginRegistry()
    reg.add(_mcp_plugin(tmp_path, "cc/a"))
    reg.add(_mcp_plugin(tmp_path, "cc/b"))
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    got = disc.enabled_plugin_mcp_servers(active_ids={"cc/a"})
    assert list(got.keys()) == ["a:srv"]


def test_merge_active_ids(tmp_path, monkeypatch):
    reg = PluginRegistry()
    reg.add(_mcp_plugin(tmp_path, "cc/a"))
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    merged = disc.merge_plugin_mcp_servers({"servers": {}}, active_ids=set())
    assert merged["servers"] == {}  # none active → nothing folded in
