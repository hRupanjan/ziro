"""Import a Claude-Code plugin directory into the canonical Plugin model (F32).

A thin caller over ``ziro.plugins.manifest``, which owns every parsing rule: this
module only maps the manifest, the marketplace entry and the components onto
``Plugin``. Pure (filesystem read + parse only), never raises; every rejected
piece is a string in ``Plugin.import_errors``.

``Plugin.has_bin`` is read from the literal ``bin/`` directory name. On a
case-insensitive filesystem (Windows, macOS) a plugin shipping ``Bin`` gets the
grant and the runtime resolves the same directory, while on Linux the name is
invisible to both; the consent text always says ``bin/``.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlparse

from ziro.plugins.entry_source import source_resolves_to_root
from ziro.plugins.manifest import (  # noqa: F401  (_read_frontmatter: kept for old importers)
    _contained,
    _is_dir,
    _is_file,
    _load_json,
    _read_frontmatter,
    RawManifest,
    load_manifest,
    resolve_components,
)
from ziro.plugins.models import (
    Plugin,
    PluginComponent,
    PluginDependency,
    PluginOrigin,
    PluginSource,
    add_note,
    cap_notes,
    parse_dependencies,
)
from ziro.plugins.notes import NODE_NOTE
from ziro.plugins.node_deps import NODE_LOCKFILES
from ziro.plugins.text import printable_ascii
from ziro.plugins.user_config import (
    OPTIONS_TRUNCATED_NOTE,
    UserConfigOption,
    annotate_refs,
    parse_user_config,
    refuse_shell_refs,
)


def _is_url(value: str) -> bool:
    try:
        parsed = urlparse(value)
    except ValueError:  # e.g. an unbalanced IPv6 bracket
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _author(value: object) -> tuple[str, str, str]:
    if isinstance(value, str):
        return value, "", ""
    if isinstance(value, dict):
        return str(value.get("name") or ""), str(value.get("email") or ""), str(value.get("url") or "")
    return "", "", ""


def _raw_field(manifest: RawManifest | None, *names: str) -> object:
    """First present manifest key among ``names`` (camel and snake spellings; extras included), else None."""
    if manifest is None:
        return None
    data = manifest.model_dump(by_alias=True)
    return next((data[n] for n in names if n in data), None)


def _plugin_settings(plugin_dir: Path, manifest_value: object) -> tuple[dict[str, str], list[str]]:
    """Root ``settings.json`` (an object) replaces the manifest ``settings`` key whole; only ``agent`` and
    ``subagentStatusLine`` (stored as its command string, never run) are kept."""
    errors: list[str] = []
    raw: object = manifest_value
    path = plugin_dir / "settings.json"
    if _is_file(path) and _contained(plugin_dir, [path], "settings.json", errors):  # _contained notes an escape
        value, ok = _load_json(path)
        if not ok:
            return {}, ["settings.json is not valid JSON"]
        if not isinstance(value, dict):
            return {}, [*errors, "settings.json must be a JSON object"]
        raw = value
    if raw is None:
        return {}, errors
    if not isinstance(raw, dict):
        return {}, [*errors, "settings must be an object"]
    out: dict[str, str] = {}
    agent = raw.get("agent")
    if "agent" in raw:
        if isinstance(agent, str) and agent:
            out["agent"] = agent
        else:
            errors.append("settings.agent must be a string")
    line = raw.get("subagentStatusLine")
    if isinstance(line, dict) and isinstance(line.get("command"), str):
        out["subagentStatusLine"] = line["command"]
        errors.append("settings.subagentStatusLine is not supported in Ziro")
    return out, errors


def _shown(text: object) -> str:
    return printable_ascii(str(text))[:80]


MAX_CHANNELS = 20


def _channel_errors(raw: object, mcp_names: set[str]) -> list[str]:
    if not isinstance(raw, list):
        return ["channels must be an array"]
    errors: list[str] = []
    if len(raw) > MAX_CHANNELS:
        errors.append(f"channels has more than {MAX_CHANNELS} entries")
        raw = raw[:MAX_CHANNELS]
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            errors.append(f"channels[{i}] must be an object")
            continue
        errors += [f'channels[{i}]: unknown key "{_shown(k)}"'
                   for k in item if k not in ("server", "displayName", "userConfig")]
        server = item.get("server")
        if not isinstance(server, str) or not server:
            errors.append(f"channels[{i}]: server is required")
        elif server not in mcp_names:
            errors.append(f'channels[{i}]: server "{_shown(server)}" is not an MCP server of this plugin')
        errors += [f"channels[{i}].{e}" for e in parse_user_config(item.get("userConfig"))[1]]
    return errors


class _ManifestExtras(TypedDict):
    """The PR 4 fields of a plugin: a typed bundle, so a rename in
    ``UserConfigOption`` or ``PluginDependency`` is a type error here (and not a
    silent ``**extras`` that mypy cannot check)."""

    user_config_schema: dict[str, UserConfigOption]
    dependencies: list[PluginDependency]
    settings: dict[str, str]


def _manifest_extras(
    plugin_dir: Path, manifest: RawManifest | None, components: list[PluginComponent], plugin_name: str,
    entry: Mapping[str, object] | None = None,
) -> tuple[_ManifestExtras, list[PluginComponent], list[str]]:
    """The PR 4 pass over a resolved plugin: userConfig, dependencies, refusals, refs, settings, channels.

    ``dependencies`` come from the manifest; a manifest that declares none falls back to the
    marketplace entry's (the way Claude Code declares them there), like every other entry field."""
    schema, errors = parse_user_config(_raw_field(manifest, "userConfig", "user_config"))
    uc_failed = any(e != OPTIONS_TRUNCATED_NOTE for e in errors)
    raw_deps = _raw_field(manifest, "dependencies")
    if raw_deps is None and entry:
        raw_deps = entry.get("dependencies")
    dependencies, dep_errors = parse_dependencies(raw_deps)
    errors += dep_errors
    enabled = _raw_field(manifest, "defaultEnabled", "default_enabled")
    if enabled is not None and not isinstance(enabled, bool):
        errors.append("defaultEnabled must be a boolean")
    components, refusals = refuse_shell_refs(components)
    errors += refusals
    annotate_refs(components, plugin_dir)
    settings, setting_errors = _plugin_settings(plugin_dir, _raw_field(manifest, "settings"))
    errors += setting_errors
    agent = settings.get("agent")
    if agent is not None and not any(
        c.kind == "agent" and agent in (c.name, f"{plugin_name}:{c.name}") for c in components
    ):
        del settings["agent"]
        errors.append(f'settings.agent "{_shown(agent)}" does not name an agent of this plugin')
    channels = _raw_field(manifest, "channels")
    channel_errors = (
        _channel_errors(channels, {c.name for c in components if c.kind == "mcp_server"})
        if channels is not None else []
    )
    errors += channel_errors
    if channels is not None and not channel_errors:
        errors.append("channels are not supported in Ziro")
    # parse_user_config notes make the plugin strict, except the benign truncation note
    if uc_failed or channel_errors:
        components, dependencies = [], []
        settings.pop("agent", None)
    fields: _ManifestExtras = {"user_config_schema": schema, "dependencies": dependencies, "settings": settings}
    return fields, components, errors


def _is_root_entry(entry: Mapping[str, object] | None, base: Path) -> bool:
    """Whether the marketplace entry points at the marketplace root (K10).

    The source is resolved the way the marketplace parser resolves it, so every
    spelling of the root is the root (``.``, ``./``, ``local``, ``./.``, the
    object form)."""
    if not entry:
        return False
    return source_resolves_to_root(entry.get("source"), base)


def _node_note(plugin_dir: Path, plugin_id: str) -> str | None:
    """The D60 note for a plugin whose Node packages are not installed.

    ``None`` when the plugin is not a Node plugin (no ``package.json``), when it
    has no lockfile, or when its packages are installed (in the plugin tree or in
    the plugin data dir). The data dir is keyed by the id the plugin is
    INSTALLED under (the ledger id), which is the id the runtime hands to
    ``${CLAUDE_PLUGIN_DATA}``. A read only: it never creates a dir, and never
    raises.
    """
    try:
        if not _is_file(plugin_dir / "package.json"):
            return None
        if not any(_is_file(plugin_dir / name) for name in NODE_LOCKFILES):
            return None
        if _is_dir(plugin_dir / "node_modules"):
            return None
        from ziro.plugins.vars import data_root, sanitize_plugin_id

        if _is_dir(data_root() / sanitize_plugin_id(plugin_id) / "node_modules"):
            return None
    except Exception:  # noqa: BLE001 - a note is never worth an exception
        return None
    return NODE_NOTE


def import_claude_code(
    plugin_dir: Path,
    *,
    source: PluginSource | None = None,
    scope: str = "user",
    entry: Mapping[str, object] | None = None,
    name_hint: str | None = None,
    origin: PluginOrigin = "marketplace",
    plugin_id: str | None = None,
) -> Plugin:
    """Parse a Claude-Code plugin directory into a canonical Plugin.

    ``plugin_id`` is the id the tree is INSTALLED under (the ledger id). It is
    used for the plugin data dir of the Node note, which the runtime keys by
    that id. It never becomes the plugin's own id."""
    manifest, errors = load_manifest(plugin_dir)
    m = manifest or RawManifest.model_validate({})
    e: Mapping[str, object] = entry or {}
    entry_name = e.get("name")
    name = m.name or (entry_name if isinstance(entry_name, str) else "") or name_hint or plugin_dir.name
    owner = "local"
    if source and source.kind == "git":
        parts = source.locator.rstrip("/").split("/")
        if len(parts) >= 2:
            owner = parts[-2]
        from ziro.plugins.inline import SYNTHETIC_MARKETS

        if owner.casefold() in SYNTHETIC_MARKETS:  # `inline/<name>` is a session plugin's id, never an install's
            owner = "local"
    author, author_email, author_url = _author(m.author or e.get("author"))
    homepage = m.homepage or (str(e["homepage"]) if e.get("homepage") else "")
    # K10: a marketplace-root entry that lists skills loads ONLY those. The
    # rule is decided here (the tree is the marketplace root) and applied where
    # the skill dirs are known, so a declared skill is never dropped.
    root_skills_only = (
        origin == "marketplace"
        and e.get("skills") is not None
        and _is_root_entry(entry, plugin_dir)
    )
    if homepage and not _is_url(homepage):
        components: list[PluginComponent] = []
        errors.append("homepage is not a valid URL")
    else:
        components, comp_errors = resolve_components(
            plugin_dir, manifest, plugin_name=name, entry=entry, root_skills_only=root_skills_only)
        errors += comp_errors
    extras: _ManifestExtras
    extras, components, extra_errors = _manifest_extras(plugin_dir, manifest, components, name, entry)
    errors += extra_errors
    entry_display, entry_enabled = e.get("displayName"), e.get("defaultEnabled")
    if origin == "inline":  # the id is bound to the source from the start: the bundle cache keys on it
        from ziro.plugins.inline import inline_id

        plugin_id_value = inline_id(name, plugin_dir.resolve())
    else:
        plugin_id_value = f"{owner}/{name}"
    plugin = Plugin(
        id=plugin_id_value,
        name=name,
        version=m.version or str(e.get("version") or ""),
        source=source,
        description=m.description or str(e.get("description") or ""),
        author=author,
        author_email=author_email,
        author_url=author_url,
        homepage=homepage,
        components=components,
        scope=scope,  # type: ignore[arg-type]
        display_name=(entry_display if isinstance(entry_display, str) and entry_display else m.display_name) or "",
        default_enabled=(
            entry_enabled if isinstance(entry_enabled, bool)
            else m.default_enabled if isinstance(m.default_enabled, bool) else True
        ),
        license=m.license or "",
        keywords=m.keywords,
        repository=str(m.repository.get("url", "")) if isinstance(m.repository, dict) else m.repository or "",
        has_bin=_is_dir(plugin_dir / "bin"),
        import_errors=list(dict.fromkeys(errors)),
        origin=origin,
        # the PR 4 fields are passed by name (typed), not through ``**extras``
        user_config_schema=extras["user_config_schema"],
        dependencies=extras["dependencies"],
        settings=extras["settings"],
    )
    from ziro.plugins.frontmatter import apply_frontmatter

    apply_frontmatter(plugin, plugin_dir)
    # X6: the bundles of the plugin are extracted and translated here (the
    # consent manifest and the MCP surfacing read the result).
    from ziro.plugins.extras import apply_extras

    apply_extras(plugin_dir, plugin)
    if origin != "claude-code":  # D93: a Claude Code install already has its packages
        # the data dir is keyed by the id the plugin is installed under (the
        # ledger id), which is the id the runtime hands to the plugin.
        note = _node_note(plugin_dir, plugin_id or plugin.id)
        if note is not None:
            add_note(plugin, note)
    plugin.import_errors = cap_notes(plugin.import_errors)
    return plugin
