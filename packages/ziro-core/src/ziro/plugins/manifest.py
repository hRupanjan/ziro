"""Claude Code plugin manifest: load ``.claude-plugin/plugin.json`` and apply the path rules.

Pure and import-light (stdlib, pydantic, ``ziro.skills.frontmatter``); import and
discovery never raise, every rejected piece becomes a string in an ``errors`` list.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, field_validator

from ziro.plugins.models import PluginComponent
from ziro.skills.frontmatter import read_frontmatter

COMPONENT_KEYS: tuple[str, ...] = (
    "skills", "commands", "agents", "hooks", "mcpServers", "lspServers", "outputStyles", "workflows", "experimental",
)
ENTRY_COMPONENT_KEYS: tuple[str, ...] = (
    "skills", "commands", "agents", "hooks", "mcpServers", "lspServers", "outputStyles",
)

_ROOT_MANIFEST_NOTE = "plugin.json at the plugin root is ignored; the manifest belongs in .claude-plugin/plugin.json"

_read_frontmatter = read_frontmatter


class RawManifest(BaseModel):
    """``plugin.json`` as written: lenient scalars, component keys kept raw."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    name: str | None = None
    version: str | None = None
    description: str | None = None
    homepage: str | None = None
    license: str | None = None
    display_name: str | None = Field(None, alias="displayName")
    author: str | dict[str, JsonValue] | None = None
    repository: str | dict[str, JsonValue] | None = None
    keywords: list[str] = Field(default_factory=list)
    default_enabled: JsonValue = Field(None, alias="defaultEnabled")
    skills: JsonValue = None
    commands: JsonValue = None
    agents: JsonValue = None
    hooks: JsonValue = None
    mcp_servers: JsonValue = Field(None, alias="mcpServers")
    lsp_servers: JsonValue = Field(None, alias="lspServers")
    output_styles: JsonValue = Field(None, alias="outputStyles")
    workflows: JsonValue = None
    experimental: JsonValue = None
    settings: JsonValue = None

    @field_validator("name", "version", "description", "homepage", "license", "display_name", mode="before")
    @classmethod
    def _text(cls, v: object) -> object:
        return v if v is None or isinstance(v, str) else str(v)

    @field_validator("repository", mode="before")
    @classmethod
    def _repository(cls, v: object) -> object:
        return v if isinstance(v, (str, dict)) else None

    @field_validator("keywords", mode="before")
    @classmethod
    def _keywords(cls, v: object) -> list[str]:
        return [k for k in v if isinstance(k, str)] if isinstance(v, list) else []


def component_view(manifest: RawManifest | None) -> dict[str, JsonValue]:
    """The component keys the manifest sets, under their CC (alias) names."""
    if manifest is None:
        return {}
    dumped = manifest.model_dump(by_alias=True, exclude_none=True)
    return {k: v for k, v in dumped.items() if k in COMPONENT_KEYS}


def load_manifest(plugin_dir: Path) -> tuple[RawManifest | None, list[str]]:
    """Read ``plugin_dir/.claude-plugin/plugin.json``; a bad file is ``None`` plus a note."""
    notes: list[str] = []
    manifest: RawManifest | None = None
    path = plugin_dir / ".claude-plugin" / "plugin.json"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            notes.append("plugin.json is not valid JSON")
        else:
            if not isinstance(data, dict):
                notes.append("plugin.json must be a JSON object")
            else:
                try:
                    manifest = RawManifest.model_validate(data)
                except ValidationError as exc:
                    notes.append(f"plugin.json is invalid: {exc.errors()[0]['msg']}")
    if (plugin_dir / "plugin.json").is_file():
        notes.append(_ROOT_MANIFEST_NOTE)
    return manifest, notes


def resolve_path(plugin_dir: Path, rel: str, *, key: str, errors: list[str]) -> Path | None:
    """Resolve a manifest path inside ``plugin_dir``; a rejected one appends a note and gives ``None``."""
    from ziro.sources.base import UnsafePathError, check_rel_path

    if not isinstance(rel, str):
        errors.append(f"{key} path must be a string")
        return None
    escapes = f"{key} path escapes plugin directory: {rel}"
    if rel in (".", "./"):
        if key == "skills":
            return plugin_dir
        errors.append(f'{key} path must start with "./": {rel}')
        return None
    if not rel.startswith("./"):
        errors.append(f'{key} path must start with "./": {rel}')
        return None
    rest = rel[2:].rstrip("/")
    if not rest:
        if key == "skills":
            return plugin_dir
        errors.append(f"{key} path not found: {rel}")
        return None
    try:
        check_rel_path(rest)
    except UnsafePathError:
        errors.append(escapes)
        return None
    target = plugin_dir / rest
    try:
        inside = target.resolve().is_relative_to(plugin_dir.resolve())
    except OSError:
        inside = False
    if not inside:
        errors.append(escapes)
        return None
    if not target.exists():
        errors.append(f"{key} path not found: {rel}")
        return None
    return target


def _as_list(value: JsonValue) -> list[JsonValue]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _rel(plugin_dir: Path, p: Path) -> str:
    return p.relative_to(plugin_dir).as_posix()


def _walk_md(d: Path, suffix: str) -> list[Path]:
    return sorted(
        p for p in d.rglob(f"*{suffix}")
        if p.is_file() and not any(part.startswith(".") for part in p.relative_to(d).parts)
    )


def _skills(plugin_dir: Path, view: Mapping[str, JsonValue], extra: Mapping[str, JsonValue],
            plugin_name: str, errors: list[str]) -> list[PluginComponent]:
    """Skills from ``skills/``, manifest/entry ``skills`` paths, single-skill dirs and a root ``SKILL.md`` (X7).

    Extra notes: ``skill id is not usable: <id>``, ``skills path must be a directory: <rel>``,
    ``skill "<id>" is declared more than once; the first is used``.
    """
    from ziro.sources.base import safe_id

    dirs: list[tuple[Path, str]] = []
    if (plugin_dir / "skills").is_dir():
        dirs.append((plugin_dir / "skills", "default"))
    for raw in _as_list(view.get("skills")) + _as_list(extra.get("skills")):
        p = resolve_path(plugin_dir, raw, key="skills", errors=errors)  # type: ignore[arg-type]
        if p is None:
            continue
        if not p.is_dir():
            errors.append(f"skills path must be a directory: {raw}")
            continue
        dirs.append((p, "manifest-path"))
    declared = "skills" in view or "skills" in extra
    if not dirs and not declared and (plugin_dir / "SKILL.md").is_file():
        dirs.append((plugin_dir, "default"))  # X7: the plugin root is one skill
    root_key = plugin_dir.resolve()
    seen_dirs: set[Path] = set()
    seen_ids: set[str] = set()
    out: list[PluginComponent] = []
    for d, origin in dirs:
        if d.resolve() in seen_dirs:
            continue
        seen_dirs.add(d.resolve())
        if (d / "SKILL.md").is_file():
            cands = [(d, True)]
        else:
            cands = [(c, False) for c in sorted(d.iterdir())
                     if c.is_dir() and not c.name.startswith(".") and (c / "SKILL.md").is_file()]
        for sd, single in cands:
            fm, body = _read_frontmatter(sd / "SKILL.md")
            if sd.resolve() == root_key:
                fm_name = fm.get("name")
                sid = fm_name if isinstance(fm_name, str) and safe_id(fm_name) else plugin_name
            else:
                sid = sd.name
            if not safe_id(sid):
                errors.append(f"skill id is not usable: {sid}")
                continue
            if sid in seen_ids:
                errors.append(f'skill "{sid}" is declared more than once; the first is used')
                continue
            seen_ids.add(sid)
            out.append(PluginComponent(
                kind="skill", name=str(fm.get("name") or sid), path=_rel(plugin_dir, sd / "SKILL.md"),
                payload={"description": fm.get("description", ""), "body": body,
                         "root": _rel(plugin_dir, sd if single else d) or ".",
                         "skill_id": sid, "single": single, "origin": origin}))
    return out


def resolve_components(plugin_dir: Path, manifest: RawManifest | None, *, plugin_name: str,
                       entry: dict | None = None) -> tuple[list[PluginComponent], list[str]]:
    """Every component of the plugin plus the notes for rejected pieces (skills so far)."""
    errors: list[str] = []
    view = component_view(manifest)
    extra: dict[str, JsonValue] = {}  # Task 9 fills both from ``entry``
    comps = _skills(plugin_dir, view, extra, plugin_name, errors)
    return comps, errors
