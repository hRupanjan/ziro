"""Tests for ``ziro.core.skills_catalog`` (the /skills source of truth).

Offline + filesystem-only: builds a fake skills/ tree in a tmp dir and asserts the
catalog reads name/description from each SKILL.md frontmatter, sorts by id, honours
the scope filter, and degrades gracefully on missing / malformed frontmatter.
"""

from __future__ import annotations

from pathlib import Path

from ziro.core import skills_catalog
from ziro.core.skills_catalog import SkillInfo, list_skills


def _make_skill(root: Path, skill_id: str, frontmatter: str | None, body: str = "x") -> None:
    d = root / skill_id
    d.mkdir(parents=True)
    text = f"---\n{frontmatter}\n---\n\n{body}\n" if frontmatter is not None else body
    (d / "SKILL.md").write_text(text, encoding="utf-8")


def test_lists_skills_with_name_and_description(tmp_path: Path):
    _make_skill(tmp_path, "deep-research", "name: Deep Research\ndescription: Multi-source research.")
    _make_skill(tmp_path, "pdf", "name: PDF\ndescription: Work with PDFs.")
    skills = list_skills(tmp_path)
    assert [s.skill_id for s in skills] == ["deep-research", "pdf"]  # sorted by id
    by_id = {s.skill_id: s for s in skills}
    assert by_id["deep-research"].name == "Deep Research"
    assert by_id["deep-research"].description == "Multi-source research."
    assert isinstance(skills[0], SkillInfo)


def test_falls_back_to_dir_name_without_frontmatter(tmp_path: Path):
    _make_skill(tmp_path, "no-meta", frontmatter=None, body="# A skill with no frontmatter")
    [sk] = list_skills(tmp_path)
    assert sk.name == "no-meta"        # id stands in for a missing name
    assert sk.description == ""


def test_malformed_frontmatter_does_not_raise(tmp_path: Path):
    _make_skill(tmp_path, "broken", "name: [unterminated\ndescription: : :")
    [sk] = list_skills(tmp_path)       # must not raise
    assert sk.skill_id == "broken"
    assert sk.name == "broken"


def test_skips_non_skill_dirs_and_hidden(tmp_path: Path):
    _make_skill(tmp_path, "real", "name: Real\ndescription: d")
    (tmp_path / "loose-file.md").write_text("not a skill", encoding="utf-8")
    (tmp_path / "no-skill-md").mkdir()          # dir without SKILL.md
    _make_skill(tmp_path, ".hidden", "name: H\ndescription: d")
    ids = [s.skill_id for s in list_skills(tmp_path)]
    assert ids == ["real"]


def test_scope_restricts_to_allowlist(tmp_path: Path):
    _make_skill(tmp_path, "a", "name: A\ndescription: d")
    _make_skill(tmp_path, "b", "name: B\ndescription: d")
    _make_skill(tmp_path, "c", "name: C\ndescription: d")
    ids = [s.skill_id for s in list_skills(tmp_path, scope={"a", "c"})]
    assert ids == ["a", "c"]


def test_missing_dir_returns_empty(tmp_path: Path):
    assert list_skills(tmp_path / "does-not-exist") == []


def test_repo_skills_are_discoverable():
    # The shipped library is non-empty and reads cleanly (smoke over the real dir).
    skills = list_skills()
    ids = {s.skill_id for s in skills}
    assert {"deep-research", "pdf"} <= ids


# --- F39: no-arg list_skills merges across layered roots -------------------

def test_list_skills_merges_layers_project_shadows_bundled(monkeypatch, tmp_path: Path):
    """No-arg list_skills() unions the skill_roots() layers, deduped by id;
    a more-specific layer shadows a bundled skill of the same id."""
    proj = tmp_path / "proj"
    bundled = tmp_path / "bundled"
    _make_skill(proj, "shared", "name: Project Shared\ndescription: p")
    _make_skill(proj, "only-proj", "name: OP\ndescription: p")
    _make_skill(bundled, "shared", "name: Bundled Shared\ndescription: b")
    _make_skill(bundled, "only-bundled", "name: OB\ndescription: b")
    # skill_roots is resolved lazily; patch it to our two fake layers.
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [proj, bundled])

    skills = list_skills()
    by_id = {s.skill_id: s for s in skills}
    assert set(by_id) == {"shared", "only-proj", "only-bundled"}
    assert by_id["shared"].name == "Project Shared"  # project shadows bundled
    assert [s.skill_id for s in skills] == sorted(by_id)  # sorted by id


def test_list_skills_explicit_dir_still_single_root(tmp_path: Path):
    """A positional skills_dir keeps the old single-root behavior (back-compat)."""
    proj = tmp_path / "proj"
    _make_skill(proj, "a", "name: A\ndescription: d")
    assert [s.skill_id for s in list_skills(proj)] == ["a"]


def test_list_skills_scope_applies_across_layers(monkeypatch, tmp_path: Path):
    proj = tmp_path / "proj"
    bundled = tmp_path / "bundled"
    _make_skill(proj, "a", "name: A\ndescription: d")
    _make_skill(bundled, "b", "name: B\ndescription: d")
    _make_skill(bundled, "c", "name: C\ndescription: d")
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [proj, bundled])
    assert [s.skill_id for s in list_skills(scope={"a", "c"})] == ["a", "c"]


# --- F33.1: enabled plugin skills surface into /skills ---------------------

def _make_plugin_skill(root: Path, plugin: str, skill_id: str, name: str) -> None:
    d = root / plugin
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(f'{{"name":"{plugin}"}}', encoding="utf-8")
    (d / "skills" / skill_id).mkdir(parents=True)
    (d / "skills" / skill_id / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: d\n---\nx\n", encoding="utf-8")


def test_list_skills_includes_enabled_plugin_skills(tmp_path: Path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    native = tmp_path / "native"
    _make_skill(native, "nativeone", "name: N\ndescription: d")
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [native])
    _make_plugin_skill(tmp_path / "plugins", "p", "plugskill", "PS")
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n", enabled_state={})
    ids = [s.skill_id for s in list_skills()]
    assert "nativeone" in ids and "plugskill" in ids


def test_list_skills_native_shadows_plugin_on_id_clash(tmp_path: Path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    native = tmp_path / "native"
    _make_skill(native, "shared", "name: NativeShared\ndescription: d")
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [native])
    _make_plugin_skill(tmp_path / "plugins", "p", "shared", "PluginShared")
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n", enabled_state={})
    by_id = {s.skill_id: s for s in list_skills()}
    assert by_id["shared"].name == "NativeShared"  # native wins the clash


def test_list_skills_scans_each_plugin_once(tmp_path: Path, monkeypatch):
    # /skills froze the TUI: each skill re-walked every plugin (and resolved every skill dir),
    # 2480 scans for 20 one-skill plugins.
    from ziro.plugins import discovery

    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [])
    real = discovery._skill_entries
    calls = 0

    def counting(p):
        nonlocal calls
        calls += 1
        return real(p)

    monkeypatch.setattr(discovery, "_skill_entries", counting)

    def scans(n: int) -> int:
        nonlocal calls
        root = tmp_path / f"plugins{n}"
        for i in range(n):
            _make_plugin_skill(root, f"p{i}", f"s{i}", f"S{i}")
        monkeypatch.setattr(discovery, "_REGISTRY", None)
        discovery.reload_registry(native_roots=[root], claude_code_dir=tmp_path / "n", enabled_state={})
        calls = 0
        assert len(list_skills()) == n
        return calls

    assert (scans(5), scans(20)) == (5, 20)  # one scan per plugin, linear in plugin count


def test_list_skills_no_plugin_roots_when_registry_unbuilt(tmp_path: Path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)  # not built → no plugin skills
    native = tmp_path / "native"
    _make_skill(native, "only", "name: O\ndescription: d")
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [native])
    assert [s.skill_id for s in list_skills()] == ["only"]
