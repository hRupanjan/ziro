"""Read-only reader for the plugin keys of Claude Code's settings files (spec D13, D58).
Ziro never writes these files."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from loguru import logger

_ALIASES: dict[str, str] = {
    "extraKnownMarketplaces": "additionalMarketplaces",
    "strictKnownMarketplaces": "allowedMarketplaces",
}


@dataclass(frozen=True)
class CCSettings:
    enabled_plugins: Mapping[str, bool] = field(default_factory=dict)
    # CC key -> its ``options`` object; user settings file only (D67).
    plugin_configs: Mapping[str, Mapping[str, object]] = field(default_factory=dict)
    extra_known_marketplaces: Mapping[str, Mapping[str, object]] = field(default_factory=dict)
    # None = unset (no allowlist); an empty tuple refuses every marketplace.
    strict_known_marketplaces: tuple[Mapping[str, object], ...] | None = None
    blocked_marketplaces: tuple[Mapping[str, object], ...] = ()


def user_settings_dir() -> Path:
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(override).expanduser() if override else Path.home() / ".claude"


def default_project_dir() -> Path | None:
    from ziro.core.paths import resolve_workspace_root

    return resolve_workspace_root()


def cc_key(plugin_id: str) -> str:
    if "@" in plugin_id:
        return plugin_id
    owner, sep, name = plugin_id.partition("/")
    return f"{name}@{owner}" if sep and name else plugin_id


def _read(path: Path) -> dict[str, object]:
    # ValueError covers bad JSON and non-UTF-8; RecursionError a deeply nested file;
    # OSError covers EACCES, a missing file and a symlink loop.
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _get(layer: Mapping[str, object], key: str) -> object:
    if key in layer:
        return layer[key]
    alias = _ALIASES.get(key)
    return layer.get(alias) if alias else None


def _sources(value: object) -> tuple[Mapping[str, object], ...] | None:
    if not isinstance(value, list):
        return None
    return tuple(v for v in value if isinstance(v, dict))


def _entries(value: object) -> dict[str, Mapping[str, object]]:
    if not isinstance(value, dict):
        return {}
    return {k: MappingProxyType(dict(v)) for k, v in value.items() if isinstance(v, dict)}


def load_cc_settings(project_dir: Path | None) -> CCSettings:
    """Merge the plugin keys of the user, project and local CC settings files.
    Never raises; an unreadable file counts as empty."""
    try:
        user = _read(user_settings_dir() / "settings.json")
        project: dict[str, object] = {}
        local: dict[str, object] = {}
        trusted = False
        if project_dir is not None:
            project = _read(project_dir / ".claude" / "settings.json")
            local = _read(project_dir / ".claude" / "settings.local.json")
            if project or local:
                from ziro.core import trust

                trusted = trust.is_trusted(project_dir)
        layers = (user, project, local)  # lowest precedence first

        enabled: dict[str, bool] = {}
        for layer in layers:
            raw = _get(layer, "enabledPlugins")
            if isinstance(raw, dict):
                enabled.update({k: v for k, v in raw.items() if isinstance(v, bool)})

        configs: dict[str, Mapping[str, object]] = {}
        raw_configs = user.get("pluginConfigs")
        if isinstance(raw_configs, dict):
            for key, entry in raw_configs.items():
                if isinstance(entry, dict) and isinstance(entry.get("options"), dict):
                    configs[key] = MappingProxyType(dict(entry["options"]))

        extra: dict[str, Mapping[str, object]] = {}
        for i, layer in enumerate(layers):
            if i == 0 or trusted:  # a cloned repo adds marketplaces only once trusted
                extra.update(_entries(_get(layer, "extraKnownMarketplaces")))

        strict: tuple[Mapping[str, object], ...] | None = None
        blocked: list[Mapping[str, object]] = []
        for layer in layers:
            lst = _sources(_get(layer, "strictKnownMarketplaces"))
            if lst is not None:
                strict = lst if strict is None else tuple(e for e in strict if e in lst)
            blocked.extend(_sources(layer.get("blockedMarketplaces")) or ())

        return CCSettings(
            enabled_plugins=MappingProxyType(enabled),
            plugin_configs=MappingProxyType(configs),
            extra_known_marketplaces=MappingProxyType(extra),
            strict_known_marketplaces=strict,
            blocked_marketplaces=tuple(blocked),
        )
    except Exception:  # noqa: BLE001, a settings file must never break discovery
        logger.debug("cc settings unreadable")
        return CCSettings()
