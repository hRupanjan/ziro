"""Import a Claude-Code plugin directory into the canonical Plugin model (F32).

A thin caller over ``ziro.plugins.manifest``, which owns every parsing rule: this
module only maps the manifest, the marketplace entry and the components onto
``Plugin``. Pure (filesystem read + parse only), never raises; every rejected
piece is a string in ``Plugin.import_errors``.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlparse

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
from ziro.plugins.models import Plugin, PluginComponent, PluginOrigin, PluginSource

_SETTINGS_KEYS = ("agent", "subagentStatusLine")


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


def _settings(plugin_dir: Path, manifest_value: object, errors: list[str]) -> dict[str, str]:
    """Root ``settings.json`` (an object) beats the manifest ``settings`` key; only two string keys are kept."""
    path = plugin_dir / "settings.json"
    raw: object = manifest_value
    if _is_file(path) and _contained(plugin_dir, [path], "settings.json", errors):  # _contained notes an escape
        value, ok = _load_json(path)
        if not ok:
            errors.append("settings.json is not valid JSON")
        elif isinstance(value, dict):
            raw = value
        else:
            errors.append("settings.json must be a JSON object")
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if k in _SETTINGS_KEYS and isinstance(v, str)}


def import_claude_code(
    plugin_dir: Path,
    *,
    source: PluginSource | None = None,
    scope: str = "user",
    entry: Mapping[str, object] | None = None,
    name_hint: str | None = None,
    origin: PluginOrigin = "marketplace",
) -> Plugin:
    """Parse a Claude-Code plugin directory into a canonical Plugin."""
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
    author, author_email, author_url = _author(m.author or e.get("author"))
    homepage = m.homepage or (str(e["homepage"]) if e.get("homepage") else "")
    if homepage and not _is_url(homepage):
        components: list[PluginComponent] = []
        errors.append("homepage is not a valid URL")
    else:
        components, comp_errors = resolve_components(plugin_dir, manifest, plugin_name=name, entry=entry)
        errors += comp_errors
    entry_display, entry_enabled = e.get("displayName"), e.get("defaultEnabled")
    plugin = Plugin(
        id=f"{owner}/{name}",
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
        settings=_settings(plugin_dir, m.settings, errors),
        has_bin=_is_dir(plugin_dir / "bin"),
        import_errors=errors,
        origin=origin,
    )
    from ziro.plugins.frontmatter import apply_frontmatter

    apply_frontmatter(plugin, plugin_dir)
    return plugin
