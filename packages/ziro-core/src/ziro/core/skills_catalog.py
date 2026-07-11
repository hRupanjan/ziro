"""Enumerate the skills library (``skills/<id>/SKILL.md``) for display surfaces.

A skill is a directory under ``skills/`` containing a ``SKILL.md`` whose YAML
frontmatter carries ``name`` + ``description`` (the same convention the indexer
and the harness use). This module only *reads* that on-disk metadata — it never
touches the vector index — so ``/skills`` shows the real library the agent can
reach via ``search_skills`` regardless of whether ``python -m skills.loader`` has
been run yet.

Pure stdlib + ``yaml``; safe to import from the torch-free TUI shell.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from ziro.core.paths import SKILLS_DIR, skill_roots


@dataclass(frozen=True)
class SkillInfo:
    """One skill's display metadata, read from its ``SKILL.md`` frontmatter."""

    name: str          # frontmatter `name`, falling back to the directory id
    description: str    # frontmatter `description`, or "" when absent
    skill_id: str       # the directory name (the id load_skill_ref expects)
    path: Path          # the SKILL.md path


def _read_frontmatter(md_path: Path) -> dict:
    """Parse the leading ``---`` fenced YAML frontmatter of a SKILL.md.

    Mirrors ``ziro.core.agent_md.parse_agent_md`` but keeps only the metadata (the
    Markdown body is irrelevant here). Missing / malformed frontmatter → ``{}``;
    never raises on content.
    """
    try:
        text = md_path.read_text(encoding="utf-8")
    except OSError:
        return {}
    stripped = text.lstrip()
    if not stripped.startswith("---"):
        return {}
    rest = stripped[3:]
    end = rest.find("\n---")
    if end == -1:
        return {}
    try:
        loaded = yaml.safe_load(rest[:end])
    except yaml.YAMLError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _plugin_skill_roots() -> list[Path]:
    """Enabled plugins' ``skills/`` dirs (F33.1), appended AFTER the native roots
    so a native/bundled skill shadows a plugin one of the same id. Empty until the
    plugin registry has been built (launch / ``/plugins``); import-guarded so the
    torch-free catalog never hard-depends on the plugins package."""
    try:
        from ziro.plugins.discovery import enabled_plugin_skill_roots

        return enabled_plugin_skill_roots()
    except Exception:  # noqa: BLE001 — plugin surfacing must never break /skills
        return []


def _skills_in_root(root: Path, scope: set[str] | None) -> list[SkillInfo]:
    """Every skill directly under a single ``root``, honoring ``scope``."""
    if not root.is_dir():
        return []
    out: list[SkillInfo] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith((".", "__")):
            continue
        md = child / "SKILL.md"
        if not md.is_file():
            continue
        if scope is not None and child.name not in scope:
            continue
        fm = _read_frontmatter(md)
        name = str(fm.get("name") or child.name)
        desc = str(fm.get("description") or "").strip()
        out.append(
            SkillInfo(name=name, description=desc, skill_id=child.name, path=md)
        )
    return out


def list_skills(
    skills_dir: Path | None = None, *, scope: set[str] | None = None
) -> list[SkillInfo]:
    """Every skill the agent can reach, sorted by id.

    With no ``skills_dir``, the library is the **bottom-to-top union** of
    :func:`ziro.core.paths.skill_roots` (F39) — ``<proj>/.ziro/skills`` →
    ``~/.ziro/skills`` → bundled ``skills/`` — deduped by ``skill_id`` so a
    more-specific layer shadows a bundled skill of the same id. A positional
    ``skills_dir`` restricts the scan to that one root (back-compat).

    ``scope`` (a set of skill ids) restricts the result to those skills — used to
    mirror a subagent's ``skills:`` allowlist; ``None`` returns the full library
    (the top-level agent's reach).
    """
    if skills_dir is not None:
        roots: list[Path] = [skills_dir]
    else:
        roots = list(skill_roots()) + _plugin_skill_roots()
        roots = roots or [SKILLS_DIR]
    seen: dict[str, SkillInfo] = {}
    for root in roots:
        for info in _skills_in_root(root, scope):
            seen.setdefault(info.skill_id, info)  # first (most-specific) layer wins
    return sorted(seen.values(), key=lambda s: s.skill_id)
