from pathlib import Path

import pytest

from ziro.core.agent_profiles import AgentProfile, all_subagent_profiles
from ziro.sources import SkillLibrary, ZiroDefaults, default_skill_library, default_subagent_library


def _skill(root: Path, sid: str, name: str, extra: str = "") -> None:
    (root / sid).mkdir(parents=True, exist_ok=True)
    (root / sid / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\n{extra}\n", encoding="utf-8")


def _roots(monkeypatch, native: list[Path], plugin: list[Path], owners: dict[str, str] | None = None) -> None:
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: native)
    monkeypatch.setattr("ziro.plugins.discovery.enabled_plugin_skill_roots", lambda: plugin)
    monkeypatch.setattr("ziro.plugins.discovery.plugin_skill_owners", lambda: owners or {})


def test_roots_origins_shadowing_and_read(tmp_path, monkeypatch):
    ws, bundled, plug = tmp_path / "ws", tmp_path / "b", tmp_path / "p"
    _skill(ws, "shared", "Sw"); _skill(bundled, "shared", "Sb"); _skill(bundled, "b_skill", "B"); _skill(plug, "p_skill", "P")
    (ws / "shared" / "g.md").write_text("from ws", encoding="utf-8")
    (bundled / "shared" / "g.md").write_text("from bundled", encoding="utf-8")
    _roots(monkeypatch, [ws, bundled], [plug], {"p_skill": "market/acme"})
    monkeypatch.setattr("ziro.sources.defaults.BUNDLED_SKILLS_DIR", bundled)
    assert ZiroDefaults().skill_roots() == [ws, bundled, plug] and ZiroDefaults(plugins=False).skill_roots() == [ws, bundled]
    # This test overrides the roots, so it must not reuse the process-wide
    # library whose source and index may have been initialized by another test.
    by_id = {m.skill_id: m for m in SkillLibrary([ZiroDefaults()]).catalog()}
    assert (by_id["shared"].name, by_id["shared"].origin) == ("Sw", "workspace")
    assert by_id["b_skill"].origin == "bundled" and by_id["b_skill"].path == bundled / "b_skill" / "SKILL.md"
    assert (by_id["p_skill"].origin, by_id["p_skill"].plugin) == ("plugin", "acme")
    assert ZiroDefaults().read("skills/shared/g.md") == "from ws"


def test_skill_roots_do_not_build_plugin_registry(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    native = tmp_path / "native-skills"
    plugin = tmp_path / "plugin-skills"
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [native])
    monkeypatch.setattr(discovery, "enabled_plugin_skill_roots", lambda: [plugin])
    monkeypatch.setattr(discovery, "combined_skill_roots", lambda: pytest.fail("must not build plugin registry"))
    assert ZiroDefaults().skill_roots() == [native, plugin]


def test_subagents_follow_layers(tmp_path, monkeypatch):
    hi, lo = tmp_path / "hi", tmp_path / "lo"
    for layer, ids in ((hi, ["b", "shared"]), (lo, ["a", "shared"])):
        (layer / ".subagents").mkdir(parents=True)
        for i in ids:
            (layer / ".subagents" / f"{i}.agent.md").write_text(f"---\nname: {layer.name}\n---\nx", encoding="utf-8")
    monkeypatch.setattr("ziro.core.agent_profiles.resolve_config_layers", lambda: [hi, lo])
    monkeypatch.setattr("ziro.plugins.discovery.enabled_plugin_agent_specs", lambda: [])
    profiles = all_subagent_profiles()
    assert [p.agent_id for p in profiles] == ["b", "shared", "a"] and all(isinstance(p, AgentProfile) for p in profiles)
    assert profiles[1].name == "hi" and profiles[1].agent_md_path == hi / ".subagents" / "shared.agent.md"
    assert default_skill_library() is default_skill_library() and default_subagent_library() is default_subagent_library()
