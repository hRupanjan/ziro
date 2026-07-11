"""Discover installed plugins from disk into a cached ``PluginRegistry`` (F41).

The read-only precursor to the F34 installer: it scans the native ziro plugin
dirs (``<proj>/.ziro/plugins`` → ``~/.ziro/plugins``, most-specific first) and
imports Claude-Code plugins the user already has, reading CC's authoritative
``~/.claude/plugins/installed_plugins.json`` rather than globbing marketplace
source trees. A per-user ``~/.ziro/plugins_state.json`` holds the enabled flag
(default on) that the F42 ``/plugins`` command toggles — inert until F33 surfaces
components into the running agent.

Import-light (stdlib + json + the F32 pydantic model + pure CC adapter); every
parse failure is non-fatal. No torch, no graph.
"""

from __future__ import annotations

import json
from pathlib import Path

from ziro.plugins.adapters.import_claude_code import import_claude_code
from ziro.plugins.models import Plugin, PluginSource
from ziro.plugins.registry import PluginRegistry

_STATE_FILE = "plugins_state.json"
_COMPONENT_MARKERS = ("skills", "agents", "commands", "hooks", ".mcp.json")


# --- enabled-state ledger ---------------------------------------------------

def _state_path() -> Path:
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / _STATE_FILE


def load_enabled_state() -> dict[str, bool]:
    """The persisted ``{plugin_id: enabled}`` map, or ``{}`` when absent/malformed
    (never raises)."""
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): bool(v) for k, v in data.items()}


def set_enabled(plugin_id: str, enabled: bool) -> None:
    """Persist the enabled flag for one plugin to ``~/.ziro/plugins_state.json``."""
    state = load_enabled_state()
    state[plugin_id] = enabled
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


# --- discovery --------------------------------------------------------------

def _native_plugin_roots() -> list[Path]:
    """``plugins/`` dirs across the config layers, most-specific first."""
    from ziro.core.paths import resolve_config_layers

    return [layer / "plugins" for layer in resolve_config_layers()
            if (layer / "plugins").is_dir()]


def _looks_like_plugin(d: Path) -> bool:
    if (d / ".claude-plugin" / "plugin.json").is_file():
        return True
    return any((d / marker).exists() for marker in _COMPONENT_MARKERS)


def _discover_native(root: Path) -> list[Plugin]:
    """Every plugin dir directly under a native ``plugins/`` root."""
    out: list[Plugin] = []
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        if not _looks_like_plugin(d):
            continue
        try:
            out.append(import_claude_code(
                d, source=PluginSource(kind="local", locator=str(d)), scope="user"))
        except Exception:  # noqa: BLE001 — one bad plugin never sinks discovery
            continue
    return out


def _discover_claude_code(cc_dir: Path) -> list[Plugin]:
    """Import the plugins CC lists in ``installed_plugins.json`` (authoritative
    installed set), each keyed ``<plugin>@<marketplace>``."""
    manifest = cc_dir / "installed_plugins.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    plugins_map = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(plugins_map, dict):
        return []
    out: list[Plugin] = []
    for key, records in plugins_map.items():
        if not isinstance(records, list) or not records:
            continue
        rec = records[0]  # first/newest install record
        if not isinstance(rec, dict):
            continue
        install_path = rec.get("installPath")
        if not isinstance(install_path, str):
            continue
        pdir = Path(install_path)
        if not pdir.is_dir():
            continue
        pname, _, market = str(key).partition("@")
        scope: str = str(rec["scope"]) if rec.get("scope") in ("user", "project") else "user"
        try:
            plugin = import_claude_code(
                pdir, source=PluginSource(kind="marketplace", locator=str(key)), scope=scope)
        except Exception:  # noqa: BLE001 — skip a plugin that fails to parse
            continue
        plugin.id = f"{market or 'cc'}/{pname or plugin.name}"
        out.append(plugin)
    return out


def discover_plugins(
    *,
    native_roots: list[Path] | None = None,
    claude_code_dir: Path | None = None,
    enabled_state: dict[str, bool] | None = None,
) -> list[Plugin]:
    """All plugins found on disk, deduped by id (native shadows CC, most-specific
    native root wins), enabled flag applied, sorted by id. Args are injectable so
    the defaults (config layers + ``~/.claude/plugins`` + the state ledger) can be
    overridden in tests."""
    if native_roots is None:
        native_roots = _native_plugin_roots()
    if claude_code_dir is None:
        claude_code_dir = Path.home() / ".claude" / "plugins"
    if enabled_state is None:
        enabled_state = load_enabled_state()

    seen: dict[str, Plugin] = {}
    for root in native_roots:
        for p in _discover_native(Path(root)):
            seen.setdefault(p.id, p)
    for p in _discover_claude_code(Path(claude_code_dir)):
        seen.setdefault(p.id, p)

    plugins = list(seen.values())
    for p in plugins:
        p.enabled = enabled_state.get(p.id, True)
    return sorted(plugins, key=lambda p: p.id)


# --- cached registry --------------------------------------------------------

_REGISTRY: PluginRegistry | None = None


def get_registry() -> PluginRegistry:
    """The process-cached plugin registry, built on first use."""
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = reload_registry()
    return _REGISTRY


def reload_registry(**kw) -> PluginRegistry:
    """Re-scan disk into a fresh registry and cache it (F42 ``/reload-plugins``)."""
    global _REGISTRY
    reg = PluginRegistry()
    for p in discover_plugins(**kw):
        reg.add(p)
    _REGISTRY = reg
    return reg


def set_plugin_enabled(plugin_id: str, enabled: bool) -> bool:
    """Persist the enabled flag and update the cached registry in place. Returns
    False when no discovered plugin has that id (nothing changed)."""
    reg = get_registry()
    match = next((p for p in reg.plugins() if p.id == plugin_id), None)
    if match is None:
        return False
    set_enabled(plugin_id, enabled)
    match.enabled = enabled
    return True
