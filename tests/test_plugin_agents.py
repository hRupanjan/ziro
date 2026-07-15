"""F33.2: enabled plugin agents surface as spawn-only subagent profiles.

They join ``all_subagent_profiles()`` (so the spawn tool lists them and the
orchestrator can resolve them), namespaced ``<plugin>:<agent>``, native subagents
shadowing a plugin one of the same id. Registry cache reset by the autouse
conftest fixture; built explicitly per test off tmp dirs (no real ~/.claude).
"""

from __future__ import annotations

from pathlib import Path


def _make_plugin_with_agent(root: Path, plugin: str, agent: str) -> Path:
    d = root / plugin
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(f'{{"name":"{plugin}"}}', encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / f"{agent}.md").write_text(
        f"---\nname: {agent}\ndescription: an agent\n---\nYou are {agent}.\n", encoding="utf-8")
    return d


def test_all_subagent_profiles_includes_enabled_plugin_agents(tmp_path: Path, monkeypatch):
    from ziro.core import agent_profiles as ap
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    d = _make_plugin_with_agent(tmp_path / "plugins", "mp", "reviewer")
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n", enabled_state={})

    ids = [p.agent_id for p in ap.all_subagent_profiles()]
    assert "mp:reviewer" in ids
    # native subagents are still present (not clobbered)
    assert "scout" in ids

    prof = ap.get_subagent_profile("mp:reviewer")
    assert prof.agent_md_path == d / "agents" / "reviewer.md"
    assert prof.name == "reviewer"
    assert prof.enabled is True


def test_plugin_agents_absent_when_registry_unbuilt(monkeypatch):
    from ziro.core import agent_profiles as ap
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)  # not built
    ids = [p.agent_id for p in ap.all_subagent_profiles()]
    assert not any(":" in i for i in ids)  # no namespaced plugin agents


def test_native_subagent_shadows_plugin_on_id_clash(tmp_path: Path, monkeypatch):
    from ziro.core import agent_profiles as ap
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    # a plugin whose namespaced id would be "scout:..." can't clash with native
    # "scout"; construct a clash by making the plugin's namespaced id equal a
    # native id is impossible (native ids have no ":"). Instead assert dedupe:
    # two plugins offering the same "<plugin>:<agent>" — first (registry order) wins.
    _make_plugin_with_agent(tmp_path / "a", "mp", "dup")
    _make_plugin_with_agent(tmp_path / "b", "mp", "dup")
    discovery.reload_registry(
        native_roots=[tmp_path / "a", tmp_path / "b"], claude_code_dir=tmp_path / "n",
        enabled_state={})
    ids = [p.agent_id for p in ap.all_subagent_profiles()]
    assert ids.count("mp:dup") == 1  # deduped
