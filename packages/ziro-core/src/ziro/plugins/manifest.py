"""Claude Code plugin manifest: load ``.claude-plugin/plugin.json`` and apply the path rules.

Pure and import-light (stdlib, pydantic, ``ziro.skills.frontmatter``); import and
discovery never raise, every rejected piece becomes a string in an ``errors`` list.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import cast
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, field_validator

from ziro.core.readonly import read_text_capped
from ziro.plugins.models import Grant, PluginComponent
from ziro.plugins.notes import NO_SKILLS_NOTE, ROOT_SKILLS_NOTE
from ziro.plugins.text import printable_ascii
from ziro.plugins.user_config import refs_in
from ziro.skills.frontmatter import read_frontmatter, tool_list

COMPONENT_KEYS: tuple[str, ...] = (
    "skills", "commands", "agents", "hooks", "mcpServers", "lspServers", "outputStyles", "workflows", "experimental",
)
ENTRY_COMPONENT_KEYS: tuple[str, ...] = (
    "skills", "commands", "agents", "hooks", "mcpServers", "lspServers", "outputStyles",
)

_ROOT_MANIFEST_NOTE = "plugin.json at the plugin root is ignored; the manifest belongs in .claude-plugin/plugin.json"

# D55: a theme file is DATA (a palette of colours), but it is still a file the
# plugin controls. A theme bigger than this is refused before it is parsed: the
# parse is what would cost the memory.
MAX_THEME_BYTES = 64 * 1024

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

    @field_validator("author", "repository", mode="before")
    @classmethod
    def _author_repository(cls, v: object) -> object:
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
    if _is_file(path) and not _contained(plugin_dir, [path], "", []):
        notes.append(".claude-plugin/plugin.json path escapes plugin directory")
    elif _is_file(path):
        try:
            data = json.loads(read_text_capped(path))
        except (OSError, ValueError, RecursionError):  # ValueError: bad JSON or UTF-8
            notes.append("plugin.json is not valid JSON")
        else:
            if not isinstance(data, dict):
                notes.append("plugin.json must be a JSON object")
            else:
                try:
                    manifest = RawManifest.model_validate(data)
                except ValidationError as exc:
                    notes.append(f"plugin.json is invalid: {exc.errors()[0]['msg']}")
    if _is_file(plugin_dir / "plugin.json"):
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
        exists = inside and target.exists()
    except (OSError, ValueError, RuntimeError):  # NUL byte, symlink loop, name too long: unusable, never raise
        errors.append(f"{key} path not found: {rel}")
        return None
    if not inside:
        errors.append(escapes)
        return None
    if not exists:
        errors.append(f"{key} path not found: {rel}")
        return None
    return target


def _as_list(value: JsonValue) -> list[JsonValue]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _rel(plugin_dir: Path, p: Path) -> str:
    return p.relative_to(plugin_dir).as_posix()


def _is_file(p: Path) -> bool:
    """``Path.is_file`` that treats EACCES (re-raised on Python 3.11) as absent."""
    try:
        return p.is_file()
    except OSError:
        return False


def _is_dir(p: Path) -> bool:
    try:
        return p.is_dir()
    except OSError:
        return False


def _contained(plugin_dir: Path, files: list[Path], key: str, errors: list[str]) -> list[Path]:
    """``files`` whose resolved path stays inside ``plugin_dir``; a symlink out of it is noted and dropped."""
    kept: list[Path] = []
    for p in files:
        try:
            inside = p.resolve().is_relative_to(plugin_dir.resolve())
        except (OSError, ValueError, RuntimeError):  # symlink loop, NUL byte: unusable, never raise
            inside = False
        if inside:
            kept.append(p)
        else:
            errors.append(f"{key} path escapes plugin directory: {_rel(plugin_dir, p)}")
    return kept


MAX_COMPONENTS_PER_KIND = 5000  # a plugin has a handful; a hostile tree must not cost minutes of parsing
MAX_WALK_DEPTH = 32


def _capped(items: list[Path], key: str, errors: list[str]) -> list[Path]:
    if len(items) > MAX_COMPONENTS_PER_KIND:
        errors.append(f"{key} has more than {MAX_COMPONENTS_PER_KIND} entries; the rest are not loaded")
        return items[:MAX_COMPONENTS_PER_KIND]
    return items


def _walk_md(plugin_dir: Path, d: Path, suffix: str, key: str, errors: list[str]) -> list[Path]:
    """The files named ``*suffix`` below ``d`` (hidden names and symlinked dirs skipped), sorted.

    An explicit stack with a depth limit: a tree nested thousands deep cannot raise RecursionError."""
    found: list[Path] = []
    too_deep = False
    stack = [(d, 0)]
    try:
        while stack:
            current, depth = stack.pop()
            with os.scandir(current) as it:
                entries = list(it)
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if depth + 1 > MAX_WALK_DEPTH:
                        too_deep = True
                    else:
                        stack.append((Path(entry.path), depth + 1))
                elif entry.name.endswith(suffix) and entry.is_file():
                    found.append(Path(entry.path))
                if len(found) > MAX_COMPONENTS_PER_KIND:  # no need to walk on: the cap drops the rest
                    stack.clear()
                    break
    except OSError:  # EACCES under d: skip the whole walk, never raise
        errors.append(f"{key} path not found: {_rel(plugin_dir, d) or '.'}")
        return []
    if too_deep:
        errors.append(f"{key} path is nested more than {MAX_WALK_DEPTH} directories deep; deeper files are not loaded")
    return _contained(plugin_dir, _capped(sorted(found), key, errors), key, errors)


def _skills(plugin_dir: Path, view: Mapping[str, JsonValue], extra: Mapping[str, JsonValue],
            plugin_name: str, errors: list[str], *, root_skills_only: bool = False) -> list[PluginComponent]:
    """Skills from ``skills/``, manifest/entry ``skills`` paths, single-skill dirs and a root ``SKILL.md`` (X7).

    ``root_skills_only`` is K10: the plugin IS the marketplace root and its
    entry lists the skills it wants, so the root's default ``skills/`` folder is
    not scanned at all. The rule is decided HERE, where the dirs are known: a
    default folder that was scanned first would win the id of a declared skill
    (and the rule would then drop the winner, losing the skill the entry
    declared).

    Extra notes: ``skill id is not usable: <id>``, ``skills path must be a directory: <rel>``,
    ``skill "<id>" is declared more than once; the first is used``.
    """
    from ziro.sources.base import safe_id

    dirs: list[tuple[Path, str]] = []
    if not root_skills_only and _is_dir(plugin_dir / "skills"):
        dirs.append((plugin_dir / "skills", "default"))
    for raw in _as_list(view.get("skills")) + _as_list(extra.get("skills")):
        p = resolve_path(plugin_dir, raw, key="skills", errors=errors)  # type: ignore[arg-type]
        if p is None:
            continue
        if not _is_dir(p):
            errors.append(f"skills path must be a directory: {raw}")
            continue
        dirs.append((p, "manifest-path"))
    declared = "skills" in view or "skills" in extra
    if not dirs and not declared and _is_file(plugin_dir / "SKILL.md"):
        dirs.append((plugin_dir, "default"))  # X7: the plugin root is one skill
    root_key = plugin_dir.resolve()
    seen_dirs: set[Path] = set()
    seen_skill_dirs: set[Path] = set()
    seen_ids: set[str] = set()
    out: list[PluginComponent] = []
    for d, origin in dirs:
        if d.resolve() in seen_dirs:
            continue
        seen_dirs.add(d.resolve())
        cands: list[tuple[Path, bool]] = []
        try:
            if (d / "SKILL.md").is_file():
                cands = [(d, True)]
            else:
                for c in sorted(d.iterdir()):
                    try:
                        if c.is_dir() and not c.name.startswith(".") and (c / "SKILL.md").is_file():
                            cands.append((c, False))
                    except OSError:  # one unreadable skill dir must not hide its siblings
                        errors.append(f"skills path not found: {_rel(plugin_dir, c)}")
        except OSError:
            errors.append(f"skills path not found: {_rel(plugin_dir, d) or '.'}")
            continue
        if len(cands) > MAX_COMPONENTS_PER_KIND:
            errors.append(f"skills has more than {MAX_COMPONENTS_PER_KIND} entries; the rest are not loaded")
            cands = cands[:MAX_COMPONENTS_PER_KIND]
        cands = [(sd, single) for sd, single in cands if _contained(plugin_dir, [sd / "SKILL.md"], "skills", errors)
                and _contained(plugin_dir, [sd], "skills", errors)]
        for sd, single in cands:
            if sd.resolve() in seen_skill_dirs:  # the same skill reached twice (default scan and a declared dir)
                continue
            seen_skill_dirs.add(sd.resolve())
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
    if root_skills_only:
        # K10: the default skills of the marketplace root are ignored because the
        # entry lists the skills it wants. The note says so (the user cannot see
        # what was skipped), and the "no usable skills" note says when the
        # declared list yielded nothing at all.
        if _is_dir(plugin_dir / "skills") or _is_file(plugin_dir / "SKILL.md"):
            errors.append(ROOT_SKILLS_NOTE)
        if not [c for c in out if c.payload.get("origin") == "manifest-path"]:
            errors.append(NO_SKILLS_NOTE)
    return out


def _default_ignored(plugin_dir: Path, folder: str, key: str, declared: list[Path], errors: list[str]) -> None:
    """Note a default folder that exists while the manifest sets ``key`` and points nowhere into it."""
    root = plugin_dir / folder
    if _is_dir(root) and not any(p == root or p.is_relative_to(root) for p in declared):
        errors.append(f'Default {folder}/ folder is ignored because the manifest sets "{key}"')


def _allowed_tools(value: object) -> list[str]:
    return list(tool_list(value) or ())


def _agent(plugin_dir: Path, md: Path, name: str, origin: str) -> PluginComponent:
    fm, body = _read_frontmatter(md)
    return PluginComponent(kind="agent", name=name, path=_rel(plugin_dir, md),
                           payload={"frontmatter": fm, "system_prompt": body, "origin": origin})


def _agents(plugin_dir: Path, view: Mapping[str, JsonValue], extra: Mapping[str, JsonValue],
            errors: list[str]) -> list[PluginComponent]:
    """Agents from the default ``agents/`` tree (nested names ``a:b``) or from manifest/entry ``agents`` paths."""
    out: list[PluginComponent] = []
    if "agents" not in view and "agents" not in extra:
        root = plugin_dir / "agents"
        for md in _walk_md(plugin_dir, root, ".md", "agents", errors) if _is_dir(root) else []:
            fm, _ = _read_frontmatter(md)
            name = ":".join([*md.relative_to(root).parent.parts, str(fm.get("name") or md.stem)])
            out.append(_agent(plugin_dir, md, name, "default"))
        return out
    declared: list[Path] = []
    for raw in _as_list(view.get("agents")) + _as_list(extra.get("agents")):
        p = resolve_path(plugin_dir, raw, key="agents", errors=errors)  # type: ignore[arg-type]
        if p is None:
            continue
        declared.append(p)
        if not _is_file(p) or p.suffix != ".md":
            errors.append(f"agents path must be a .md file: {raw}")
            continue
        fm, _ = _read_frontmatter(p)
        out.append(_agent(plugin_dir, p, str(fm.get("name") or p.stem), "manifest-path"))
    _default_ignored(plugin_dir, "agents", "agents", declared, errors)
    return out


def _command(plugin_dir: Path, name: str, spec: Mapping[str, JsonValue], fm: dict[str, object], body: str,
             path: str, origin: str) -> PluginComponent:
    # Templates run shell during expansion via inline !`cmd` or a fenced ```! block: a shell_exec grant,
    # so the prompt-macro surface filters such a command (ziro never executes the block).
    runs_shell = "!`" in body or "```!" in body
    return PluginComponent(
        kind="command", name=name, path=path,
        payload={"description": str(spec.get("description") or fm.get("description") or ""), "template": body,
                 "argument_hint": str(spec.get("argumentHint") or fm.get("argument-hint") or ""),
                 "model": str(spec.get("model") or fm.get("model") or ""),
                 "allowed_tools": _allowed_tools(spec.get("allowedTools") or fm.get("allowed-tools")),
                 "disable_model_invocation": fm.get("disable-model-invocation") is True, "origin": origin},
        grants=[Grant(kind="shell_exec", detail="command uses !bash")] if runs_shell else [])


def _commands(plugin_dir: Path, view: Mapping[str, JsonValue], extra: Mapping[str, JsonValue],
              errors: list[str]) -> list[PluginComponent]:
    """Commands from the default ``commands/`` tree, or manifest/entry ``commands`` files, dirs and object maps."""
    out: list[PluginComponent] = []

    def scan(root: Path, origin: str) -> None:
        for md in _walk_md(plugin_dir, root, ".md", "commands", errors):
            fm, body = _read_frontmatter(md)
            name = ":".join([*md.relative_to(root).parent.parts, md.stem])
            out.append(_command(plugin_dir, name, {}, fm, body, _rel(plugin_dir, md), origin))

    if "commands" not in view and "commands" not in extra:
        if _is_dir(plugin_dir / "commands"):
            scan(plugin_dir / "commands", "default")
        return out
    declared: list[Path] = []
    for item in _as_list(view.get("commands")) + _as_list(extra.get("commands")):
        if isinstance(item, str):
            p = resolve_path(plugin_dir, item, key="commands", errors=errors)
            if p is None:
                continue
            declared.append(p)
            if _is_dir(p):
                scan(p, "manifest-path")
            else:
                fm, body = _read_frontmatter(p)
                out.append(_command(plugin_dir, p.stem, {}, fm, body, _rel(plugin_dir, p), "manifest-path"))
        elif isinstance(item, dict):
            for name, spec in item.items():
                if not isinstance(spec, dict) or ("source" in spec) == ("content" in spec):
                    errors.append(f'commands.{name}: set exactly one of "source" or "content"')
                    continue
                if "content" in spec:
                    out.append(_command(plugin_dir, name, spec, {}, str(spec["content"]), "plugin.json", "manifest-map"))
                    continue
                p = resolve_path(plugin_dir, spec["source"], key="commands", errors=errors)  # type: ignore[arg-type]
                if p is None:
                    continue
                declared.append(p)
                fm, body = _read_frontmatter(p)
                out.append(_command(plugin_dir, name, spec, fm, body, _rel(plugin_dir, p), "manifest-map"))
        else:
            errors.append("commands entries must be paths or an object map")
    _default_ignored(plugin_dir, "commands", "commands", declared, errors)
    return out


def _load_json(path: Path) -> tuple[JsonValue | None, bool]:
    """``(value, ok)``; an unreadable or invalid file is ``(None, False)``, never an exception."""
    try:
        return json.loads(read_text_capped(path)), True
    except (OSError, ValueError, RecursionError):  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        return None, False


def _hook_components(event_map: Mapping[str, JsonValue], rel_path: str, origin: str, *,
                     errors: list[str]) -> list[PluginComponent]:
    from ziro.hooks.cc import cc_hook_grants, cc_hook_import_notes, cc_matcher_note

    out: list[PluginComponent] = []
    for event, entries in event_map.items():
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                continue
            matcher_note = cc_matcher_note(entry.get("matcher"))
            for h in entry["hooks"]:  # type: ignore[union-attr]
                if not isinstance(h, dict):
                    continue
                cmd = h.get("command")
                cmd = cmd if isinstance(cmd, str) else ""
                kind = h.get("type", "command")
                out.append(PluginComponent(
                    kind="hook", name=f"{event}:{cmd[:20]}", path=rel_path,
                    payload={"cc_event": event, "matcher": entry.get("matcher", "*"), "command": cmd, "type": kind,
                             "hook_type": kind, "args": h["args"] if isinstance(h.get("args"), list) else None,
                             "timeout": h.get("timeout"), "shell": h.get("shell"), "origin": origin, "handler": dict(h)},
                    grants=cc_hook_grants(h)))
                for note in [*cc_hook_import_notes(event, h), *([matcher_note] if matcher_note else [])]:
                    if note not in errors:
                        errors.append(note)
    return out


def _hooks(plugin_dir: Path, view: Mapping[str, JsonValue], extra: Mapping[str, JsonValue],
           errors: list[str]) -> list[PluginComponent]:
    """Hooks from ``hooks/hooks.json``, manifest ``hooks`` files or inline maps, then the entry's inline map."""
    out: list[PluginComponent] = []
    default = plugin_dir / "hooks" / "hooks.json"
    if _is_file(default) and _contained(plugin_dir, [default], "hooks", errors):
        data, ok = _load_json(default)
        if not ok:
            errors.append("hooks file is not valid JSON: hooks/hooks.json")
        elif isinstance(data, dict) and isinstance(event_map := data.get("hooks"), dict):
            out += _hook_components(event_map, "hooks/hooks.json", "hooks/hooks.json", errors=errors)
    for item in _as_list(view.get("hooks")):
        if isinstance(item, str):
            p = resolve_path(plugin_dir, item, key="hooks", errors=errors)
            if p is None:
                continue
            try:
                if p.resolve() == default.resolve():
                    continue
            except (OSError, RuntimeError, ValueError):  # a symlink loop must not escape import
                pass
            data, ok = _load_json(p)
            if not ok:
                errors.append(f"hooks file is not valid JSON: {item}")
            elif isinstance(data, dict) and isinstance(event_map := data.get("hooks"), dict):
                rel = _rel(plugin_dir, p)
                out += _hook_components(event_map, rel, rel, errors=errors)
            else:
                errors.append(f'hooks file has no "hooks" object: {item}')
        elif isinstance(item, dict):
            out += _hook_components(item, "plugin.json", "plugin.json", errors=errors)
    entry_hooks = extra.get("hooks")
    if isinstance(entry_hooks, dict):
        replaced = {e: v for e, v in entry_hooks.items() if isinstance(v, list)}
        errors += [f"hooks {e}: marketplace entry value must be a list" for e, v in entry_hooks.items() if not isinstance(v, list)]
        out = [c for c in out if c.payload["cc_event"] not in replaced]  # Decision 6: replace per event
        out += _hook_components(replaced, "marketplace.json", "marketplace.json", errors=errors)
    elif entry_hooks is not None:
        errors.append("hooks not yet supported in a marketplace entry")
    return out


def _objects(raw: Mapping[str, JsonValue], errors: list[str]) -> dict[str, dict]:
    errors += [f"mcpServers {k}: server must be an object" for k, v in raw.items() if not isinstance(v, dict)]
    return {k: v for k, v in raw.items() if isinstance(v, dict)}


def _server_map(data: JsonValue, errors: list[str], *, inline: bool) -> dict[str, dict] | None:
    """The ``name -> server`` map of a ``mcpServers`` wrapper, an inline map, or a flat ``.mcp.json`` (M3)."""
    if not isinstance(data, dict):
        return None
    wrapper = data.get("mcpServers")
    if isinstance(wrapper, dict):
        return _objects(wrapper, errors)
    if inline:
        return _objects(data, errors)
    if data and all(isinstance(v, dict) and ("command" in v or "url" in v) for v in data.values()):
        return {k: v for k, v in data.items() if isinstance(v, dict)}
    return None


def _is_bundle(value: str) -> bool:
    path = value.split("?", 1)[0].split("#", 1)[0].lower()
    return path.endswith((".mcpb", ".dxt")) or value.startswith("https://")


def _mcp_servers(plugin_dir: Path, view: Mapping[str, JsonValue], extra: Mapping[str, JsonValue],
                 errors: list[str]) -> list[PluginComponent]:
    """MCP servers from ``.mcp.json`` then manifest/entry ``mcpServers`` (later name wins); bundles are only surfaced."""
    servers: dict[str, tuple[dict, str]] = {}
    bundles: list[PluginComponent] = []
    default = plugin_dir / ".mcp.json"
    if _is_file(default) and _contained(plugin_dir, [default], "mcpServers", errors):
        data, ok = _load_json(default)
        if not ok:
            errors.append("mcpServers file is not valid JSON: .mcp.json")
        else:
            servers.update({n: (c, ".mcp.json") for n, c in (_server_map(data, errors, inline=False) or {}).items()})
    items = [(i, "plugin.json") for i in _as_list(view.get("mcpServers"))]
    items += [(i, "marketplace.json") for i in _as_list(extra.get("mcpServers"))]
    for item, origin in items:
        if isinstance(item, str) and _is_bundle(item):
            try:
                stem = PurePosixPath(urlparse(item).path).stem
            except ValueError:  # malformed authority, e.g. "https://[::"
                stem = ""
            bundles.append(PluginComponent(kind="mcp_server", name=stem or "bundle", path=item,
                                           payload={"source": item, "origin": origin}))
            errors.append(f"MCP bundles are not supported yet: {item}")
        elif isinstance(item, str):
            p = resolve_path(plugin_dir, item, key="mcpServers", errors=errors)
            if p is None:
                continue
            data, ok = _load_json(p)
            if not ok:
                errors.append(f"mcpServers file is not valid JSON: {item}")
                continue
            found = _server_map(data, errors, inline=False)
            if found is None:
                errors.append(f"mcpServers file has no servers: {item}")
                continue
            servers.update({n: (c, _rel(plugin_dir, p)) for n, c in found.items()})
        elif isinstance(item, dict):
            servers.update({n: (c, origin) for n, c in (_server_map(item, errors, inline=True) or {}).items()})
        else:
            errors.append("mcpServers entries must be paths or an object map")
    out: list[PluginComponent] = []
    for name, (cfg, origin) in servers.items():
        helper = cfg.get("headersHelper")
        if str(cfg.get("type", "")).lower() == "ws" and (cfg.get("headers") or helper):
            errors.append(f"ws server {name}: headers are not supported")
            continue
        if isinstance(helper, str) and "${user_config." in helper:
            errors.append(f"${{user_config.{(refs_in(helper) or ['*'])[0]}}} is not allowed in headersHelper ({printable_ascii(name)[:80]})")
            continue
        grants: list[Grant] = []
        if cfg.get("command"):
            args = cfg.get("args", [])
            spawn = " ".join([str(cfg["command"]), *(str(a) for a in (args if isinstance(args, list) else []))])
            grants.append(Grant(kind="process_spawn", detail=spawn))
        if isinstance(helper, str):
            grants.append(Grant(kind="shell_exec", detail=f"headersHelper: {helper[:60]}"))
        out.append(PluginComponent(kind="mcp_server", name=name, path=origin,
                                   payload={"config": cfg, "origin": origin}, grants=grants))
    return out + bundles


# Caps on one LSP server entry: the consent shows every argument and variable, so a hostile file
# cannot hide the tail of a command line in a huge one.
LSP_MAX_ARGS = 64
LSP_MAX_ENV = 64
LSP_MAX_EXTENSIONS = 64
LSP_MAX_ARG_CHARS = 4096
LSP_MAX_SERVERS = 16  # per plugin: the consent shows exactly the servers that can run
LSP_MAX_TIMEOUT_MS = 300_000  # startup / shutdown / request timeout: a larger value is lowered to this
LSP_MAX_RESTARTS = 5

LSP_KEYS: frozenset[str] = frozenset({
    "command", "args", "extensionToLanguage", "transport", "env", "initializationOptions", "settings",
    "workspaceFolder", "startupTimeout", "shutdownTimeout", "restartOnCrash", "maxRestarts", "requestTimeout",
    "diagnostics",
})


def _lsp_problem(cfg: Mapping[str, JsonValue]) -> str | None:
    """The first CC schema rule ``cfg`` breaks (spec 8b, D72), as the text after ``lspServers <name>: ``."""
    for key in sorted(k for k in cfg if k not in LSP_KEYS):
        return f'unknown key "{key}"'
    command = cfg.get("command")
    if not isinstance(command, str) or not command:
        return 'missing "command"'
    ext = cfg.get("extensionToLanguage")
    if not isinstance(ext, dict) or not ext:
        return 'missing "extensionToLanguage"'
    if len(command) > LSP_MAX_ARG_CHARS or "\x00" in command:
        return "command is too long or has a NUL character"
    if len(ext) > LSP_MAX_EXTENSIONS:
        return f"extensionToLanguage has more than {LSP_MAX_EXTENSIONS} entries"
    args = cfg.get("args", [])
    if not isinstance(args, list) or len(args) > LSP_MAX_ARGS or not all(
            isinstance(a, str) and len(a) <= LSP_MAX_ARG_CHARS and "\x00" not in a for a in args):
        return f"args must be a list of at most {LSP_MAX_ARGS} short strings"
    env = cfg.get("env", {})
    if not isinstance(env, dict) or len(env) > LSP_MAX_ENV or not all(
            isinstance(v, str) and len(v) <= LSP_MAX_ARG_CHARS for v in env.values()):
        return f"env must be an object of at most {LSP_MAX_ENV} short strings"
    if "transport" in cfg and cfg["transport"] not in ("stdio", "socket"):
        return 'transport must be "stdio" or "socket"'
    if "diagnostics" in cfg and not isinstance(cfg["diagnostics"], bool):
        return "diagnostics must be a boolean"
    return None


def lsp_spawn_detail(name: str, cfg: Mapping[str, JsonValue]) -> str:
    """The consent detail of an LSP server: the EXACT command line and environment it runs
    (``${...}`` references stay references, so no option value is in it, declared sensitive or not).
    A variable that can make the process load other code is marked and its value always shown.
    Only the literal value of another variable that is shaped like a credential is redacted:
    the command, its arguments and the variable names are plugin data the user has to read,
    whatever words they contain. The detail is bound to the plugin content hash (the config is
    a file of the tree), so a new or changed server needs a new consent."""
    from ziro.memory.secrets import looks_like_secret
    from ziro.plugins.extras import _env_is_dangerous

    args = cfg.get("args")
    parts = [str(cfg.get("command") or ""), *(str(a) for a in (args if isinstance(args, list) else []))]
    detail = f"LSP server {name}: {' '.join(parts)}"
    env = cfg.get("env")
    if isinstance(env, dict) and env:
        shown = []
        for k, v in sorted((str(k), v) for k, v in env.items()):
            dangerous = _env_is_dangerous(k)
            literal = re.sub(r"\$\{[^}]*\}", "", str(v))  # a reference is no secret, the text around it may be
            hidden = not dangerous and (looks_like_secret(literal) or looks_like_secret(f"{k}={literal}"))
            shown.append(f"{k}={'<redacted>' if hidden else v}{' [dangerous]' if dangerous else ''}")
        detail = f"{detail} env: {', '.join(shown)}"
    return detail


def _lsp_map(data: JsonValue) -> dict[str, dict]:
    """The ``name -> server`` map of a ``lspServers`` wrapper or a flat ``.lsp.json`` / inline map."""
    if not isinstance(data, dict):
        return {}
    wrapper = data.get("lspServers")
    src = wrapper if isinstance(wrapper, dict) else data
    return {k: v for k, v in src.items() if isinstance(v, dict)}


def _lsp_servers(plugin_dir: Path, view: Mapping[str, JsonValue], extra: Mapping[str, JsonValue],
                 errors: list[str]) -> list[PluginComponent]:
    """LSP servers from ``.lsp.json`` then manifest/entry ``lspServers`` (later name wins); parsed, never started."""
    servers: dict[str, tuple[dict, str]] = {}
    default = plugin_dir / ".lsp.json"
    if _is_file(default) and _contained(plugin_dir, [default], "lspServers", errors):
        data, ok = _load_json(default)
        if not ok:
            errors.append("lspServers file is not valid JSON: .lsp.json")
        else:
            servers.update({n: (c, ".lsp.json") for n, c in _lsp_map(data).items()})
    items = [(i, "plugin.json") for i in _as_list(view.get("lspServers"))]
    items += [(i, "marketplace.json") for i in _as_list(extra.get("lspServers"))]
    for item, origin in items:
        if isinstance(item, str):
            p = resolve_path(plugin_dir, item, key="lspServers", errors=errors)
            if p is None:
                continue
            data, ok = _load_json(p)
            if not ok:
                errors.append(f"lspServers file is not valid JSON: {item}")
                continue
            servers.update({n: (c, _rel(plugin_dir, p)) for n, c in _lsp_map(data).items()})
        elif isinstance(item, dict):
            servers.update({n: (c, origin) for n, c in _lsp_map(item).items()})
    out: list[PluginComponent] = []
    for name, (cfg, origin) in servers.items():
        problem = _lsp_problem(cfg)
        if problem:
            errors.append(f"lspServers {name}: {problem}")
            continue
        if len(out) >= LSP_MAX_SERVERS:
            errors.append(f"lspServers has more than {LSP_MAX_SERVERS} servers; the rest are not loaded")
            break
        out.append(PluginComponent(kind="lsp_server", name=name, path=origin, payload={"config": cfg, "origin": origin},
                                   grants=[Grant(kind="process_spawn", detail=lsp_spawn_detail(name, cfg))]))
    return out


def _declared_files(plugin_dir: Path, raws: list[JsonValue], key: str, suffix: str,
                    errors: list[str]) -> tuple[list[Path], list[Path]]:
    """``(files, declared)`` for manifest paths that name a ``suffix`` file or a directory of them."""
    files: list[Path] = []
    declared: list[Path] = []
    seen: set[Path] = set()  # a dir plus a file inside it, or a repeated path, yields each file once
    for raw in raws:
        p = resolve_path(plugin_dir, raw, key=key, errors=errors)  # type: ignore[arg-type]
        if p is None:
            continue
        declared.append(p)
        if _is_dir(p):
            found = _walk_md(plugin_dir, p, suffix, key, errors)
        elif p.suffix == suffix:
            found = [p]
        else:
            errors.append(f"{key} path must be a {suffix} file or a directory: {raw}")
            continue
        for f in found:
            if (r := f.resolve()) not in seen:
                seen.add(r)
                files.append(f)
    return files, declared


def _output_styles(plugin_dir: Path, view: Mapping[str, JsonValue], extra: Mapping[str, JsonValue],
                   errors: list[str]) -> list[PluginComponent]:
    """Output styles from ``output-styles/`` or, replacing it, manifest/entry ``outputStyles`` files and dirs."""
    if "outputStyles" in view or "outputStyles" in extra:
        files, declared = _declared_files(
            plugin_dir, _as_list(view.get("outputStyles")) + _as_list(extra.get("outputStyles")),
            "outputStyles", ".md", errors)
        _default_ignored(plugin_dir, "output-styles", "outputStyles", declared, errors)
        origin = "manifest-path"
    else:
        root = plugin_dir / "output-styles"
        files, origin = (_walk_md(plugin_dir, root, ".md", "outputStyles", errors) if _is_dir(root) else []), "default"
    out: list[PluginComponent] = []
    for md in files:
        fm, body = _read_frontmatter(md)
        out.append(PluginComponent(kind="output_style", name=str(fm.get("name") or md.stem), path=_rel(plugin_dir, md),
                                   payload={"frontmatter": fm, "body": body, "origin": origin}))
    return out


def _themes(plugin_dir: Path, view: Mapping[str, JsonValue], errors: list[str]) -> list[PluginComponent]:
    """Themes from ``themes/*.json`` or, replacing it, ``experimental.themes`` files and dirs."""
    exp = view.get("experimental")
    if isinstance(exp, dict) and "themes" in exp:
        files, declared = _declared_files(plugin_dir, _as_list(exp["themes"]), "experimental.themes", ".json", errors)
        _default_ignored(plugin_dir, "themes", "experimental.themes", declared, errors)
        origin = "manifest-path"
    else:
        try:
            found = sorted((plugin_dir / "themes").glob("*.json"))
        except OSError:  # EACCES under themes/: skip it, never raise
            errors.append("experimental.themes path not found: themes")
            found = []
        files = _contained(plugin_dir, found, "experimental.themes", errors)
        origin = "default"
    out: list[PluginComponent] = []
    for p in files:
        rel = _rel(plugin_dir, p)
        # D55: a theme is DATA, but it is still a file the plugin controls: a
        # huge one is refused before it is parsed (the parse is what would cost
        # the memory).
        try:
            if p.stat().st_size > MAX_THEME_BYTES:
                errors.append(f"themes file is too large: {rel}")
                continue
        except OSError:  # the file vanished between the scan and the read
            continue
        data, ok = _load_json(p)
        if not ok:
            errors.append(f"themes file is not valid JSON: {rel}")
            continue
        name = str(data.get("name") or p.stem) if isinstance(data, dict) else p.stem
        out.append(PluginComponent(kind="theme", name=name, path=rel, payload={"config": data, "origin": origin}))
    return out


def _monitors(plugin_dir: Path, view: Mapping[str, JsonValue], errors: list[str]) -> list[PluginComponent]:
    """Monitors from ``monitors/monitors.json`` or, replacing it, ``experimental.monitors`` (a path or inline list)."""
    exp = view.get("experimental")
    items: list[tuple[JsonValue, str]] = []  # (list value, origin)
    default = plugin_dir / "monitors" / "monitors.json"
    sources: list[tuple[Path | None, JsonValue, str]] = []
    if isinstance(exp, dict) and "monitors" in exp:
        declared: list[Path] = []
        raw = exp["monitors"]
        if isinstance(raw, str):
            p = resolve_path(plugin_dir, raw, key="experimental.monitors", errors=errors)
            if p is not None:
                declared.append(p)
                sources.append((p, raw, _rel(plugin_dir, p)))
        elif isinstance(raw, list):
            sources.append((None, raw, "plugin.json"))
        _default_ignored(plugin_dir, "monitors", "experimental.monitors", declared, errors)
    elif _is_file(default) and _contained(plugin_dir, [default], "experimental.monitors", errors):
        sources.append((default, "monitors/monitors.json", "monitors/monitors.json"))
    for p, raw, origin in sources:
        if p is None:
            items.append((raw, origin))
            continue
        data, ok = _load_json(p)
        if not ok or not isinstance(data, list):
            errors.append(f"monitors file is not valid JSON: {raw}")
            continue
        items.append((data, origin))
    out: list[PluginComponent] = []
    for value, origin in items:
        for i, item in enumerate(value if isinstance(value, list) else []):
            command = item.get("command") if isinstance(item, dict) else None
            if not isinstance(item, dict) or not isinstance(command, str) or not command:
                errors.append(f'monitor entry {i} has no "command"')
                continue
            out.append(PluginComponent(kind="monitor", name=str(item.get("name") or f"monitor-{i}"), path=origin,
                                       payload={"config": item, "origin": origin},
                                       grants=[Grant(kind="shell_exec", detail=command[:60])]))
    return out


def _workflows(plugin_dir: Path, view: Mapping[str, JsonValue], errors: list[str]) -> list[PluginComponent]:
    """Workflow scripts from ``workflows/**/*.js`` or manifest ``workflows`` paths; surfaced only, Ziro runs none."""
    if "workflows" in view:
        files, declared = _declared_files(plugin_dir, _as_list(view["workflows"]), "workflows", ".js", errors)
        _default_ignored(plugin_dir, "workflows", "workflows", declared, errors)
        origin = "manifest-path"
    else:
        root = plugin_dir / "workflows"
        files, origin = (_walk_md(plugin_dir, root, ".js", "workflows", errors) if _is_dir(root) else []), "default"
    if files:
        errors.append("workflows are not supported in Ziro")
    return [PluginComponent(kind="workflow", name=p.stem, path=_rel(plugin_dir, p), payload={"origin": origin})
            for p in files]


def _entry_views(manifest: RawManifest | None, entry: Mapping[str, object] | None, *, plugin_name: str,
                 errors: list[str]) -> tuple[dict[str, JsonValue], dict[str, JsonValue]] | None:
    """``(view, extra)`` from the manifest and the marketplace entry (D62), or ``None`` on a conflict.

    Entry ``hooks`` always travel in ``extra`` (they replace per event and must be an inline map), never in the view.
    """
    view = component_view(manifest)
    if entry is None:
        return view, {}
    e = {k: cast(JsonValue, entry[k]) for k in ENTRY_COMPONENT_KEYS if entry.get(k) is not None}
    hooks = {"hooks": e.pop("hooks")} if "hooks" in e else {}
    if manifest is None:
        return e, hooks  # no manifest: the entry is the manifest
    if entry.get("strict", True) is not False:
        return view, {**e, **hooks}  # strict: entry components append
    if not e and not hooks:
        return view, {}
    declared = {k: view[k] for k in ENTRY_COMPONENT_KEYS if k in view}
    if declared and any(declared.get(k) != (e | hooks).get(k) for k in set(declared) | set(e) | set(hooks)):
        errors.append(f"Plugin {plugin_name} has conflicting manifests")
        return None
    # strict false: the entry defines the components; an equal manifest copy of its hooks is not applied twice
    return {**view, **e}, ({} if "hooks" in view else hooks)


def _cap_kinds(comps: list[PluginComponent], errors: list[str]) -> list[PluginComponent]:
    """At most ``MAX_COMPONENTS_PER_KIND`` components of any kind (a hostile file can hold millions)."""
    counts: dict[str, int] = {}
    kept: list[PluginComponent] = []
    for c in comps:
        counts[c.kind] = counts.get(c.kind, 0) + 1
        if counts[c.kind] <= MAX_COMPONENTS_PER_KIND:
            kept.append(c)
    for kind, n in counts.items():
        if n > MAX_COMPONENTS_PER_KIND:
            errors.append(f"{kind} has more than {MAX_COMPONENTS_PER_KIND} entries; the rest are not loaded")
    return kept


def resolve_components(plugin_dir: Path, manifest: RawManifest | None, *, plugin_name: str,
                       entry: Mapping[str, object] | None = None,
                       root_skills_only: bool = False) -> tuple[list[PluginComponent], list[str]]:
    """Every component of the plugin plus the notes for rejected pieces.

    ``root_skills_only`` is K10: the tree is the marketplace root and the
    entry lists the skills it wants, so the root's default ``skills/`` folder is
    never scanned."""
    errors: list[str] = []
    views = _entry_views(manifest, entry, plugin_name=plugin_name, errors=errors)
    if views is None:
        return [], errors
    view, extra = views
    comps = _skills(plugin_dir, view, extra, plugin_name, errors, root_skills_only=root_skills_only)
    comps += _agents(plugin_dir, view, extra, errors)
    comps += _commands(plugin_dir, view, extra, errors)
    comps += _hooks(plugin_dir, view, extra, errors)
    comps += _mcp_servers(plugin_dir, view, extra, errors)
    comps += _lsp_servers(plugin_dir, view, extra, errors)
    comps += _output_styles(plugin_dir, view, extra, errors)
    comps += _themes(plugin_dir, view, errors)
    comps += _monitors(plugin_dir, view, errors)
    comps += _workflows(plugin_dir, view, errors)
    return _cap_kinds(comps, errors), errors
