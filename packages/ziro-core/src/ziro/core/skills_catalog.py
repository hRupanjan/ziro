"""Enumerate the skills library for display surfaces."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SkillInfo:
    name: str
    description: str
    skill_id: str
    path: Path
    source: str = "bundled"
    plugin: str | None = None


def skill_source_tag(info: SkillInfo) -> str:
    if info.source == "plugin" and info.plugin:
        return f"plugin: {info.plugin}"
    return info.source


def list_skills(skills_dir: Path | None = None, *, scope: set[str] | None = None) -> list[SkillInfo]:
    from ziro.sources import DirectorySource, SkillLibrary, default_skill_library

    library = default_skill_library() if skills_dir is None else SkillLibrary([DirectorySource(skills_dir, layout="skills")])
    result: list[SkillInfo] = []
    for meta in library.catalog():
        if scope is not None and meta.skill_id not in scope:
            continue
        assert meta.path is not None
        result.append(SkillInfo(
            name=meta.name,
            description=meta.description,
            skill_id=meta.skill_id,
            path=meta.path,
            source="bundled" if meta.origin == "host" else meta.origin,
            plugin=meta.plugin,
        ))
    return result
