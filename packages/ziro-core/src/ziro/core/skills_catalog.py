"""Enumerate the skills library (``skills/<id>/SKILL.md``) for display surfaces.

A skill is a directory under ``skills/`` containing a ``SKILL.md`` whose YAML
frontmatter carries ``name`` + ``description`` (the same convention the indexer
and the harness use). This module only *reads* that on-disk metadata — it never
touches the vector index — so ``/skills`` shows the real library the agent can
reach via ``search_skills`` regardless of whether ``python -m ziro.skills.loader`` has
been run yet.

Pure stdlib + ``yaml``; safe to import from the torch-free TUI shell.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from ziro.core.paths import BUNDLED_SKILLS_DIR, SKILLS_DIR, skill_roots


@dataclass(frozen=True)
class SkillInfo:
    """One skill's display metadata, read from its ``SKILL.md`` frontmatter."""

    name: str          # frontmatter `name`, falling back to the directory id
    description: str    # frontmatter `description`, or "" when absent
    skill_id: str       # the directory name (the id load_skill_ref expects)
    path: Path          # the SKILL.md path
    source: str = "bundled"    # "bundled" | "workspace" | "plugin"
    plugin: str | None = None  # short plugin name, set only when source == "plugin"


def skill_source_tag(info: SkillInfo) -> str:
    """Display tag for a skill's origin: ``"bundled"``, ``"workspace"``, or
    ``"plugin: <name>"`` (bare ``"plugin"`` when no plugin name is known). The
    one place both the TUI modal and the REPL list format this, so they never
    drift apart."""
    if info.source == "plugin" and info.plugin:
        return f"plugin: {info.plugin}"
    return info.source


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


def _plugin_skill_owners_safe() -> dict[str, str]:
    """``plugin_skill_owners()`` (F33.1) — ``{skill_id: plugin_id}`` for every
    installed plugin's skill, import-guarded like ``_plugin_skill_roots`` so a
    plugins-package failure never breaks ``/skills``."""
    try:
        from ziro.plugins.discovery import plugin_skill_owners

        return plugin_skill_owners()
    except Exception:  # noqa: BLE001 — plugin surfacing must never break /skills
        return {}


def _skills_in_root(
    root: Path,
    scope: set[str] | None,
    *,
    source: str = "bundled",
    owners: dict[str, str] | None = None,
) -> list[SkillInfo]:
    """Every skill directly under a single ``root``, honoring ``scope``.

    ``source`` stamps every emitted :class:`SkillInfo`; ``owners`` (a
    ``{skill_id: plugin_id}`` map, only meaningful when ``source == "plugin"``)
    resolves the short plugin name shown alongside it.
    """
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
        plugin = None
        if owners is not None:
            owner = owners.get(child.name)
            plugin = owner.rsplit("/", 1)[-1] if owner else None
        out.append(
            SkillInfo(
                name=name,
                description=desc,
                skill_id=child.name,
                path=md,
                source=source,
                plugin=plugin,
            )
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
    ``skills_dir`` restricts the scan to that one root (back-compat; stamped
    ``source="bundled"``, the ``SkillInfo`` default).

    ``scope`` (a set of skill ids) restricts the result to those skills — used to
    mirror a subagent's ``skills:`` allowlist; ``None`` returns the full library
    (the top-level agent's reach).

    Each result is classified by the root it was found in: ``source="bundled"``
    for the shipped ``skills/`` dir, ``"workspace"`` for any other native layer
    (project/user), ``"plugin"`` for an enabled plugin's ``skills/`` dir (with
    ``.plugin`` set to that plugin's short name).
    """
    seen: dict[str, SkillInfo] = {}
    if skills_dir is not None:
        for info in _skills_in_root(skills_dir, scope):
            seen.setdefault(info.skill_id, info)
        return sorted(seen.values(), key=lambda s: s.skill_id)

    native = list(skill_roots())
    plugin_roots = _plugin_skill_roots()
    if not native and not plugin_roots:
        native = [SKILLS_DIR]
    for root in native:
        source = "bundled" if root == BUNDLED_SKILLS_DIR else "workspace"
        for info in _skills_in_root(root, scope, source=source):
            seen.setdefault(info.skill_id, info)  # first (most-specific) layer wins
    if plugin_roots:
        owners = _plugin_skill_owners_safe()
        for root in plugin_roots:
            for info in _skills_in_root(root, scope, source="plugin", owners=owners):
                seen.setdefault(info.skill_id, info)
    return sorted(seen.values(), key=lambda s: s.skill_id)
