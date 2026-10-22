"""Tests for ``SkillInfo.source``/``.plugin`` classification (bundled/workspace/plugin).

Offline + filesystem-only, mirroring ``test_skills_catalog.py``'s monkeypatch style:
fake root directories stand in for the real bundled/workspace/plugin skill roots.
"""

from __future__ import annotations

from pathlib import Path

from ziro.core import skills_catalog as sc


def _mk_skill(root: Path, skill_id: str, name: str) -> None:
    d = root / skill_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: d\n---\nbody\n", encoding="utf-8"
    )


def test_list_skills_labels_sources(tmp_path: Path, monkeypatch) -> None:
    bundled = tmp_path / "bundled"
    workspace = tmp_path / "ws"
    plugin = tmp_path / "plug"
    _mk_skill(bundled, "b_skill", "B")
    _mk_skill(workspace, "w_skill", "W")
    _mk_skill(plugin, "p_skill", "P")
    # workspace shadows a bundled id -> reachable one is workspace
    _mk_skill(bundled, "shadowed", "Sb")
    _mk_skill(workspace, "shadowed", "Sw")

    # native roots: workspace (more specific) then bundled (last)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [workspace, bundled])
    monkeypatch.setattr("ziro.sources.defaults.BUNDLED_SKILLS_DIR", bundled)
    monkeypatch.setattr("ziro.plugins.discovery.enabled_plugin_skill_roots", lambda: [plugin])
    monkeypatch.setattr("ziro.plugins.discovery.plugin_skill_owners", lambda: {"p_skill": "market/acme"})

    by_id = {s.skill_id: s for s in sc.list_skills()}
    assert by_id["b_skill"].source == "bundled"
    assert by_id["w_skill"].source == "workspace"
    assert by_id["p_skill"].source == "plugin"
    assert by_id["p_skill"].plugin == "market/acme"
    assert by_id["shadowed"].source == "workspace"  # reachable wins
    assert by_id["b_skill"].plugin is None
    assert by_id["w_skill"].plugin is None


def test_skill_info_source_plugin_default(tmp_path: Path) -> None:
    """Explicit-root back-compat callers (and bare SkillInfo()) still work: the
    new fields default rather than becoming required."""
    _mk_skill(tmp_path, "solo", "Solo")
    [info] = sc.list_skills(tmp_path)
    assert info.source == "bundled"
    assert info.plugin is None


def test_skill_source_tag() -> None:
    p = Path("x/SKILL.md")
    assert sc.skill_source_tag(sc.SkillInfo("N", "d", "i", p, "bundled")) == "bundled"
    assert sc.skill_source_tag(sc.SkillInfo("N", "d", "i", p, "workspace")) == "workspace"
    assert sc.skill_source_tag(
        sc.SkillInfo("N", "d", "i", p, "plugin", "acme")
    ) == "plugin: acme"
    assert sc.skill_source_tag(
        sc.SkillInfo("N", "d", "i", p, "plugin", None)
    ) == "plugin"
