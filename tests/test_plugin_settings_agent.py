import json

import pytest

from ziro.plugins import discovery
from ziro.plugins.registry import PluginRegistry


@pytest.fixture(autouse=True)
def _restore_registry(monkeypatch):
    monkeypatch.setattr(discovery, "_REGISTRY", discovery._REGISTRY)


def _setup(tmp_path, settings, *, user_config=None):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    d = tmp_path / "p"
    (d / ".claude-plugin").mkdir(parents=True)
    manifest = {"name": "p"}
    if user_config:
        manifest["userConfig"] = user_config
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / "rev.md").write_text(
        "---\nname: rev\ndescription: d\n---\nYou are the reviewer at ${CLAUDE_PLUGIN_ROOT}.\n", encoding="utf-8")
    (d / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    p = import_claude_code(d, source=PluginSource(kind="local", locator=str(d)), scope="user")
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    return p


def test_override_from_active_plugin(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    out = discovery.plugin_persona_override({"plugin_active_ids": [p.id]})
    assert out is not None and out.startswith("You are the reviewer at ")
    assert "${CLAUDE_PLUGIN_ROOT}" not in out
    assert discovery.plugin_persona_override({"plugin_active_ids": []}) is None


def test_namespaced_value_accepted(tmp_path):
    p = _setup(tmp_path, {"agent": "p:rev"})
    assert discovery.plugin_persona_override({"plugin_active_ids": [p.id]})


def test_no_settings_no_override(tmp_path):
    p = _setup(tmp_path, {})
    assert discovery.plugin_persona_override({"plugin_active_ids": [p.id]}) is None


def test_dropped_agent_component_is_tolerated(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    p.components = [c for c in p.components if c.kind != "agent"]  # Task 6 clears settings.agent; a stale one must not apply
    assert discovery.plugin_persona_override({"plugin_active_ids": [p.id]}) is None


def test_blocked_agent_component_gives_no_override(tmp_path):
    uc = {"TOKEN": {"type": "string", "title": "t", "description": "d", "required": True}}
    p = _setup(tmp_path, {"agent": "rev"}, user_config=uc)
    for c in p.components:
        if c.kind == "agent":
            c.payload["user_config_refs"] = ["TOKEN"]
    assert discovery.plugin_persona_override({"plugin_active_ids": [p.id]}) is None


def test_agent_file_escaping_the_plugin_root_is_ignored(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    (tmp_path / "outside.md").write_text("---\nname: x\n---\nESCAPED\n", encoding="utf-8")
    for c in p.components:
        if c.kind == "agent":
            c.path = "../outside.md"
    assert discovery.plugin_persona_override({"plugin_active_ids": [p.id]}) is None


def test_node_helper_top_level_only(monkeypatch):
    from ziro.graph import nodes

    monkeypatch.setattr(discovery, "plugin_persona_override", lambda cfg: "X")
    assert nodes._plugin_persona({}) == "X"
    assert nodes._plugin_persona({"subagent_depth": 1}) is None

    def boom(cfg):
        raise RuntimeError("x")

    monkeypatch.setattr(discovery, "plugin_persona_override", boom)
    assert nodes._plugin_persona({}) is None
