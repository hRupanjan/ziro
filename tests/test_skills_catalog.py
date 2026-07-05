"""Tests for ``ziro.core.skills_catalog`` (the /skills source of truth).

Offline + filesystem-only: builds a fake skills/ tree in a tmp dir and asserts the
catalog reads name/description from each SKILL.md frontmatter, sorts by id, honours
the scope filter, and degrades gracefully on missing / malformed frontmatter.
"""

from __future__ import annotations

from pathlib import Path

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
