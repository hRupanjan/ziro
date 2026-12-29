"""Discover installed plugins from disk into a cached ``PluginRegistry`` (F41).

The read-only precursor to the F34 installer: it scans the native ziro plugin
dirs (``<proj>/.ziro/plugins`` → ``~/.ziro/plugins``, most-specific first) and
imports Claude-Code plugins the user already has, reading CC's authoritative
``~/.claude/plugins/installed_plugins.json`` rather than globbing marketplace
source trees. A per-user ``~/.ziro/plugins_state.json`` holds the enabled flag
(default on) that the F42 ``/plugins`` command toggles — inert until F33 surfaces
components into the running agent. ``--plugin-dir`` / ``ZIRO_PLUGIN_DIRS`` plugins load last
for the session as ``inline/<name>`` and replace same-named plugins (``ziro.plugins.inline``).

Import-light (stdlib + json + the F32 pydantic model + pure CC adapter); every
parse failure is non-fatal. No torch, no graph.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Callable, TypedDict, Unpack
from urllib.parse import quote, quote_plus, urlsplit

from loguru import logger

from ziro.core.trust import one_trust_pass
from ziro.plugins.adapters.import_claude_code import import_claude_code
from ziro.plugins.models import (
    Plugin,
    PluginComponent,
    PluginDependency,
    PluginSource,
    SourceKind as PluginSourceKind,
    add_note,
)
from ziro.plugins.notes import is_informational
from ziro.plugins.registry import PluginRegistry
from ziro.plugins.text import printable_ascii
from ziro.state.threads_index import thread_plugin_overrides


if TYPE_CHECKING:
    from ziro.hooks.models import HookSpec
    from ziro.plugins.models import Plugin
    from ziro.spec import PluginConfig

_STATE_FILE = "plugins_state.json"
_COMPONENT_MARKERS = (
    "skills", "agents", "commands", "hooks", ".mcp.json", ".lsp.json", "SKILL.md",
    "output-styles", "monitors", "themes", "workflows", "bin",
)

# The plugin ids the Claude Code marketplace policy forbids (D58): a plugin that
# came from a marketplace the policy refuses is off for the session (and so are
# its dependents). It is filled by ``discover_plugins`` and read by
# ``effective_active_ids``.
POLICY_BLOCKED: set[str] = set()
# The reason every policy-blocked plugin id is off. It is filled with
# ``POLICY_BLOCKED`` and read by the session-start notice, so the notice and the
# activation always report the same plugins.
POLICY_BLOCKED_MESSAGES: dict[str, str] = {}


def policy_blocked_pairs() -> list[tuple[str, str]]:
    """The (plugin id, reason) pairs the marketplace policy keeps off.

    The same set the activation drops (``POLICY_BLOCKED``): the session-start
    notice and the activation can never disagree about which plugins are off."""
    return sorted(POLICY_BLOCKED_MESSAGES.items())


# --- enabled-state ledger ---------------------------------------------------

def _state_path() -> Path:
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / _STATE_FILE


def load_enabled_state(*, strict: bool = False) -> dict[str, bool]:
    """The persisted ``{plugin_id: enabled}`` map, or ``{}`` when absent/malformed
    (never raises). ``strict`` raises ``ValueError`` when the file EXISTS but is unreadable
    or malformed, for a caller that must not read that as "nothing is disabled"."""
    try:
        from ziro.state.fileio import read_text_retry

        data = json.loads(read_text_retry(_state_path()))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:  # ValueError covers JSONDecodeError and UnicodeDecodeError
        if strict:
            raise ValueError(f"{_STATE_FILE} is unreadable or malformed") from exc
        return {}
    return {str(k): bool(v) for k, v in data.items()}


_LAST_GOOD_STATE: dict[str, bool] | None = None  # the last enabled-state map that was read in full


def _global_state_or_last_good() -> tuple[dict[str, bool], bool]:
    """``(state, unreadable)`` for activation. A state file that exists but cannot be read (held by a scanner,
    truncated) never reads as "nothing disabled": the last map read in full stands in, and with none every
    plugin without an explicit decision stays off for now."""
    global _LAST_GOOD_STATE
    try:
        _LAST_GOOD_STATE = state = load_enabled_state(strict=True)
        return state, False
    except ValueError:
        logger.debug("{} could not be read: the last known on/off map stands in (none: plugins without a choice stay off)", _STATE_FILE)
        return (_LAST_GOOD_STATE, False) if _LAST_GOOD_STATE is not None else ({}, True)


def set_enabled(plugin_id: str, enabled: bool) -> None:
    """Persist the enabled flag for one plugin to ``~/.ziro/plugins_state.json``."""
    from ziro.plugins.marketplace import _state_guard
    from ziro.state.fileio import atomic_write_text

    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # the same lock + atomic write the registry and the install ledger use: a reader
    # never sees a half-written file (an empty map would read as "every plugin on").
    with _state_guard(path):
        try:
            state = load_enabled_state(strict=True)
        except ValueError as exc:  # writing a map built from nothing would erase every other disable flag
            raise OSError(f"{_STATE_FILE} could not be read, so it was left as it is") from exc
        state[plugin_id] = enabled
        atomic_write_text(path, json.dumps(state, indent=2, sort_keys=True))


def _is_untrusted(p: Plugin) -> bool:
    return bool(getattr(p, "untrusted_project", False))


def _folder_key(p: Plugin) -> str:
    """The enabled-state key of ``p`` in this folder. A choice about an untrusted project's plugin is kept
    under it, because another project can ship a different plugin under the same id."""
    source = getattr(p, "source", None)
    return f"{p.id}#{Path(source.locator).resolve()}" if source is not None else p.id


def _recorded_choice(p: Plugin, state: Mapping[str, bool], cc: Mapping[str, bool]) -> bool | None:
    """The user's persisted on/off choice for ``p``, or ``None``. One made for this very folder wins, so it
    outlives a trust change. An "on" recorded for the bare id does not reach an untrusted project's plugin;
    an "off" does."""
    from ziro.plugins.cc_settings import cc_key

    # Every hook run asks this for every plugin, and resolving 30 folders each time shows: look for a key first.
    if any(key.startswith(p.id) for key in state) and (here := state.get(_folder_key(p))) is not None:
        return here
    by_id = state.get(p.id, cc.get(cc_key(p.id)))
    return None if by_id and _is_untrusted(p) else by_id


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


def _resolved(path: Path) -> Path | None:
    """The resolved form of a path (None when it cannot be resolved: a symlink
    loop, an unreadable parent, a NUL byte)."""
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _within(base: Path, path: Path) -> bool:
    """Whether ``path`` is a strict child of ``base`` (both resolved).

    The plugins root itself is not a child of itself: a ledger entry that
    points at the root would make the root a plugin."""
    b = _resolved(base)
    p = _resolved(path)
    if b is None or p is None or p == b:
        return False
    return p.is_relative_to(b)


def _orphan_marker(tree: Path) -> Path:
    """The marker a superseded install tree carries (it lives NEXT TO the tree,
    so it never changes the tree's content hash)."""
    return Path(f"{tree}.orphaned_at")


def _is_orphaned(tree: Path) -> bool:
    """Whether the tree was superseded (its marker exists)."""
    try:
        return _orphan_marker(tree).exists()
    except OSError:
        return False


def _ledger_entries() -> dict[str, dict]:
    """The install ledger (empty when it cannot be read). Never raises."""
    try:
        from ziro.plugins import installer

        return installer.list_installed()
    except Exception:  # noqa: BLE001 — a broken ledger never sinks discovery
        logger.debug("the plugin install ledger could not be read")
        return {}


def _ledger_path(entry: dict) -> Path | None:
    """The install tree a ledger entry names (None when it names none)."""
    raw = entry.get("path")
    if not isinstance(raw, str) or not raw:
        return None
    return Path(raw)


def _ledger_entry_file(tree: Path) -> dict[str, object] | None:
    """The marketplace entry stored in an installed tree (None when there is
    none). Never raises."""
    try:
        data = json.loads((tree / ".ziro-entry.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):  # ValueError covers JSONDecodeError and UnicodeDecodeError
        return None
    return data if isinstance(data, dict) else None


def _ledger_trees(plugins: list[Plugin]) -> frozenset[Path]:
    """The resolved install trees the ledger owns.

    The native scan skips them: a ledger install is discovered from the ledger
    (with its recorded id), never re-derived from the tree."""
    out: set[Path] = set()
    for p in plugins:
        if p.source is None:
            continue
        resolved = _resolved(Path(p.source.locator))
        if resolved is not None:
            out.add(resolved)
    return frozenset(out)


def _discover_ledger(native_roots: list[Path]) -> list[Plugin]:
    """Every plugin the install ledger records.

    The id and the path come from the ledger (NOT from re-deriving them), so
    the id the installer recorded is the id discovery surfaces — and the trust
    and the enabled state apply to git and marketplace installs too. An entry
    whose tree is gone, was superseded (it carries an orphan marker) or lies
    outside the plugins roots is skipped.
    """
    out: list[Plugin] = []
    for plugin_id, entry in sorted(_ledger_entries().items()):
        if not isinstance(entry, dict):
            continue
        tree = _ledger_path(entry)
        if tree is None or not tree.is_dir():
            continue
        if not any(_within(root, tree) for root in native_roots):
            continue
        if _is_orphaned(tree):
            continue
        market = entry.get("marketplace")
        source = str(entry.get("source") or "")
        kind: PluginSourceKind = (
            "marketplace" if isinstance(market, str) and market
            else "git" if _looks_git_source(source) else "local")
        scope = "project" if entry.get("scope") == "project" else "user"
        raw_ref = entry.get("ref")
        ref = raw_ref if isinstance(raw_ref, str) else None
        try:
            plugin = import_claude_code(
                tree, source=PluginSource(kind=kind, locator=str(tree), ref=ref),
                scope=scope, entry=_ledger_entry_file(tree),
                name_hint=plugin_id.rsplit("/", 1)[-1], origin="marketplace",
                plugin_id=plugin_id)
        except Exception:  # noqa: BLE001 — one bad plugin never sinks discovery
            continue
        plugin.id = plugin_id
        plugin.origin_key = _ledger_origin_key(entry)
        out.append(plugin)
    return out


def _ledger_origin_key(entry: Mapping[str, object]) -> str:
    """The source identity of a ledger install: its marketplace source, else the raw source it was given."""
    from ziro.plugins import marketplace

    recorded = entry.get("market_source")
    if isinstance(recorded, dict) and recorded:
        return marketplace.source_key(recorded)
    raw = str(entry.get("source") or "")
    return marketplace.source_key({"source": "raw", "path": raw}) if raw else ""


def _looks_git_source(source: str) -> bool:
    """Whether a recorded source names a git remote."""
    from ziro.plugins import fetchers

    try:
        return fetchers.looks_git(source)
    except Exception:  # noqa: BLE001 — never raise from a discovery scan
        return False


def _discover_native(root: Path, skip: frozenset[Path] = frozenset()) -> list[Plugin]:
    """Every plugin dir directly under a native ``plugins/`` root.

    A dir the ledger already owns (the install tree) and a superseded tree (it
    carries an orphan marker) are skipped: the ledger is the source of truth
    for the installed plugins.
    """
    out: list[Plugin] = []
    if not root.is_dir():
        return out
    try:
        children = sorted(root.iterdir())
    except OSError:
        return out
    for d in children:
        if not d.is_dir() or d.name.startswith("."):
            continue
        if not _looks_like_plugin(d):
            continue
        if _is_orphaned(d):
            continue
        resolved = _resolved(d)
        if resolved is not None and resolved in skip:
            continue
        try:
            out.append(import_claude_code(
                d, source=PluginSource(kind="local", locator=str(d)), scope="user",
                origin="marketplace"))
        except Exception:  # noqa: BLE001 — one bad plugin never sinks discovery
            continue
    return out


def _load_marketplace_plugins(path: Path) -> list[dict] | None:
    """The dict items of a ``marketplace.json`` ``plugins`` list, or ``None`` when the
    file is absent, unreadable, not an object, or has no ``plugins`` list (never raises)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    items = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    return [i for i in items if isinstance(i, dict)]


def _discover_claude_code(cc_dir: Path) -> list[Plugin]:
    """Import the plugins CC lists in ``installed_plugins.json`` (authoritative
    installed set), each keyed ``<plugin>@<marketplace>``."""
    manifest = cc_dir / "installed_plugins.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # ValueError covers JSONDecodeError and UnicodeDecodeError
        return []
    plugins_map = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(plugins_map, dict):
        return []
    out: list[Plugin] = []
    markets: dict[str, list[dict] | None] = {}
    cc_keys: dict[str, str] = {}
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
        if not pdir.is_absolute():
            pdir = (cc_dir / pdir).resolve()
        if not pdir.is_dir():
            continue
        pname, _, market = str(key).partition("@")
        entry: dict | None = None
        # market comes from a JSON key: keep the marketplace.json read inside cc_dir.
        if market and market not in (".", "..") and "/" not in market and "\\" not in market:
            if market not in markets:
                markets[market] = _load_marketplace_plugins(
                    cc_dir / "marketplaces" / market / ".claude-plugin" / "marketplace.json")
            entry = next((i for i in markets[market] or [] if i.get("name") == pname), None)
        scope: str = str(rec["scope"]) if rec.get("scope") in ("user", "project") else "user"
        try:
            # locator is the on-disk install path (so F33 can find the plugin's
            # skills/agents dirs); the marketplace key survives in the id below.
            plugin = import_claude_code(
                pdir, source=PluginSource(kind="marketplace", locator=str(pdir)), scope=scope,
                entry=entry, name_hint=pname or None, origin="claude-code")
        except Exception:  # noqa: BLE001 — skip a plugin that fails to parse
            continue
        plugin.id = f"{market or 'cc'}/{pname or plugin.name}"
        if market and market not in cc_keys:
            cc_keys[market] = marketplace_source_key(_cc_market_source(cc_dir, market))
        plugin.origin_key = cc_keys.get(market, "")
        plugin.trust_entry = dict(entry) if entry else None
        out.append(plugin)
    return out


def _default_skills_dirs() -> list[tuple[Path, str]]:
    """The D60 skills-dir roots, project first so a project copy wins the id."""
    from ziro.core.paths import resolve_user_root, resolve_workspace_root
    from ziro.plugins.cc_settings import user_settings_dir

    ws = resolve_workspace_root()
    dirs = [ws / ".claude" / "skills", ws / ".ziro" / "skills",
            user_settings_dir() / "skills", resolve_user_root() / "skills"]
    seen: set[Path] = set()
    out: list[tuple[Path, str]] = []
    for d in dirs:
        key = d.resolve()
        if key not in seen:
            seen.add(key)
            out.append((d, "user"))
    return out


def _untrusted_project_roots() -> frozenset[Path]:
    """The plugin roots inside the workspace, unless the user trusted that folder. A root that is also the
    user's own (the workspace is the home folder) is not one of them."""
    from ziro.core import trust
    from ziro.core.paths import resolve_user_root, resolve_workspace_root
    from ziro.plugins.cc_settings import user_settings_dir

    ws = resolve_workspace_root()
    if trust.is_trusted(ws):
        return frozenset()
    own = {(user_settings_dir() / "skills").resolve(),
           *((resolve_user_root() / name).resolve() for name in ("skills", "plugins"))}
    roots = {(ws / rel).resolve() for rel in (".claude/skills", ".ziro/skills", ".ziro/plugins")}
    return frozenset(roots - own)


def _discover_skills_dirs(dirs: list[tuple[Path, str]]) -> list[Plugin]:
    """``<name>@skills-dir`` plugins: direct children of a skills dir holding
    ``.claude-plugin/plugin.json`` (D60). Plain skill dirs are not plugins."""
    out: list[Plugin] = []
    for root, scope in dirs:
        try:
            children = sorted(c for c in root.iterdir() if c.is_dir() and not c.name.startswith("."))
        except OSError:
            continue
        for child in children:
            try:
                if not (child / ".claude-plugin" / "plugin.json").is_file():
                    continue
                plugin = import_claude_code(
                    child, source=PluginSource(kind="local", locator=str(child)),
                    scope=scope, origin="skills-dir")
            except Exception:  # noqa: BLE001 - one bad plugin never sinks discovery
                continue
            plugin.id = f"skills-dir/{plugin.name}"
            out.append(plugin)
    return out


def marketplace_source_key(source: Mapping[str, object] | None) -> str:
    from ziro.plugins import marketplace

    return marketplace.source_key(source)


def _cc_market_source(cc_dir: Path, market: str) -> dict[str, object]:
    """The source Claude Code recorded for a marketplace in its own registry
    (``known_marketplaces.json``); ``{}`` when it names none."""
    try:
        data = json.loads((cc_dir / "known_marketplaces.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    record = data.get(market) if isinstance(data, dict) else None
    source = record.get("source") if isinstance(record, dict) else None
    return dict(source) if isinstance(source, dict) else {}


def _apply_marketplace_policy(plugins: list[Plugin], cc_dir: Path | None = None) -> None:
    """The session-start marketplace policy (D58).

    A plugin that came from a marketplace the Claude Code policy refuses is off:
    the refusal message goes into the plugin's import errors and its id into
    ``POLICY_BLOCKED`` (so the activation drops it, and its dependents with it).
    A Ziro install is checked against the source recorded when it was installed;
    a plugin Claude Code installed itself against the source in CC's own marketplace
    registry (a marketplace CC does not list fails closed while a policy is set).

    The policy is only read when an installed plugin names a marketplace: no CC
    settings are read for the unrelated installs. Never raises.
    """
    POLICY_BLOCKED.clear()
    POLICY_BLOCKED_MESSAGES.clear()
    entries = _ledger_entries()
    cc_markets: dict[str, str | None] = {}
    for p in plugins:
        record = entries.get(p.id)
        try:
            if isinstance(record, dict):
                if not (isinstance(record.get("marketplace"), str) and record["marketplace"]):
                    continue
                from ziro.plugins import installer

                message: str | None = installer.installed_policy_refusal(record)
            elif p.origin == "claude-code" and cc_dir is not None and "/" in p.id and not p.id.startswith("cc/"):
                market = p.id.split("/", 1)[0]
                if market not in cc_markets:
                    from ziro.plugins import marketplace

                    cc_markets[market] = marketplace.check_marketplace(market, _cc_market_source(cc_dir, market))
                message = cc_markets[market]
            else:
                continue
        except Exception:  # noqa: BLE001 - a broken policy never sinks discovery, and never opens the gate
            logger.debug("the marketplace policy check failed for {}", p.id)
            message = "Marketplace policy could not be checked"
        if not message:
            continue
        if message not in p.import_errors:
            p.import_errors.append(message)
        POLICY_BLOCKED.add(p.id)
        POLICY_BLOCKED_MESSAGES[p.id] = message


@one_trust_pass()
def discover_plugins(
    *,
    native_roots: list[Path] | None = None,
    claude_code_dir: Path | None = None,
    enabled_state: dict[str, bool] | None = None,
    skills_dirs: list[Path] | None = None,
    inline_dirs: list[Path] | None = None,
) -> list[Plugin]:
    """All plugins found on disk, deduped by id (native shadows CC, most-specific
    native root wins), enabled flag applied, sorted by id. Args are injectable so
    the defaults (config layers + ``~/.claude/plugins`` + the state ledger) can be
    overridden in tests. Any injected native/CC root keeps the real skills dirs out
    unless ``skills_dirs`` is passed too. ``inline_dirs`` (default: ``ZIRO_PLUGIN_DIRS``) are the
    session-only ``--plugin-dir`` plugins, folded in last (see ``ziro.plugins.inline``)."""
    explicit = native_roots is not None or claude_code_dir is not None
    skill_roots = ([(Path(d), "user") for d in skills_dirs] if skills_dirs is not None
                   else [] if explicit else _default_skills_dirs())
    if native_roots is None:
        native_roots = _native_plugin_roots()
    if claude_code_dir is None:
        from ziro.plugins.cc_settings import user_settings_dir

        claude_code_dir = user_settings_dir() / "plugins"
    injected_state = enabled_state
    unreadable = False
    if enabled_state is None:
        # the same rule as activation: a state file that cannot be read never shows as "every plugin on"
        enabled_state, unreadable = _global_state_or_last_good()

    seen: dict[str, Plugin] = {}
    # The ledger comes first: its ids and paths are the source of truth, so the
    # native scan only fills in the plugins Ziro does not own.
    ledger_plugins = _discover_ledger(native_roots)
    for p in ledger_plugins:
        seen.setdefault(p.id, p)
    ledger_paths = _ledger_trees(ledger_plugins)
    untrusted_roots = _untrusted_project_roots()
    deferred: list[Plugin] = []  # an untrusted project's plugins come last, so they never shadow another id
    for root in native_roots:
        found = _discover_native(Path(root), ledger_paths)
        if Path(root).resolve() in untrusted_roots:
            deferred += found
            continue
        for p in found:
            seen.setdefault(p.id, p)
    for p in _discover_claude_code(Path(claude_code_dir)):
        seen.setdefault(p.id, p)
    for skill_root in skill_roots:
        found = _discover_skills_dirs([skill_root])
        if skill_root[0].resolve() in untrusted_roots:
            deferred += found
            continue
        for p in found:
            seen.setdefault(p.id, p)
    for p in deferred:
        p.untrusted_project = True
        p.default_enabled = False
        seen.setdefault(p.id, p)
    from ziro.plugins.inline import fold_inline

    # Injected roots keep the real defaults out (like the skills dirs): the env list is read only when asked for.
    fold_inline(seen, [] if explicit and inline_dirs is None else inline_dirs, enabled_state,
                read_state=injected_state is None)

    plugins = list(seen.values())
    _apply_marketplace_policy(plugins, Path(claude_code_dir))
    cc = _cc_enabled()
    for p in plugins:
        choice = _recorded_choice(p, enabled_state, cc)
        p.enabled = choice if choice is not None else False if unreadable else p.default_enabled
        _note_unhashed_root(p)
        for dep in p.dependencies:
            note = f"dependency {dep.label()} is not installed"
            if dependency_id(dep, p.id) not in seen and note not in p.import_errors:
                p.import_errors.append(note)
    return sorted(plugins, key=lambda p: p.id)


def _note_unhashed_root(p: Plugin) -> None:
    """Say why a plugin loaded in place is never trusted: its root holds code the trust hash skips."""
    base = _plugin_dir(p)
    if base is None:
        return
    from ziro.core import trust

    unhashed = trust.unhashed_root_content(p.id, base)
    if unhashed:
        p.import_errors.append(
            f"never trusted: {', '.join(unhashed)} at the plugin root would run code the trust hash does not "
            "cover (this tree is loaded in place, not staged by Ziro); remove it or install the plugin with Ziro")


# --- cached registry --------------------------------------------------------

_REGISTRY: PluginRegistry | None = None
class _ScanRoots(TypedDict, total=False):
    native_roots: list[Path] | None
    claude_code_dir: Path | None
    enabled_state: dict[str, bool] | None
    skills_dirs: list[Path] | None
    inline_dirs: list[Path] | None


_REGISTRY_LOCK = threading.RLock()  # the build + the scan roots are one step
_LAST_KW: _ScanRoots = {}  # roots of the last scan, so a fresh re-read sees the same plugins


def get_registry() -> PluginRegistry:
    """The process-cached plugin registry, built on first use (once, even when the TUI's
    startup-notice worker and the UI thread ask at the same time)."""
    reg = _REGISTRY
    if reg is None:
        with _REGISTRY_LOCK:
            reg = _REGISTRY if _REGISTRY is not None else reload_registry()
    return reg


def reload_registry(**kw: Unpack[_ScanRoots]) -> PluginRegistry:
    """Re-scan disk into a fresh registry and cache it (F42 ``/reload-plugins``)."""
    global _REGISTRY, _LAST_KW
    with _REGISTRY_LOCK:
        _LAST_KW = _ScanRoots(**kw)
        reg = PluginRegistry()
        for p in discover_plugins(**kw):
            reg.add(p)
        _REGISTRY = reg
    return reg


def fresh_trust_candidate(plugin_id: str) -> tuple[Plugin, Path, str] | None:
    """Re-import from disk (same roots as the cached registry) and return ``(plugin, dir,
    trust hash)`` for consent, so what the user sees is what gets hashed. ``None`` when the
    plugin vanished or changed while it was being read."""
    from ziro.core import trust

    cached = next((p for p in get_registry().plugins() if p.id == plugin_id), None)
    base = _plugin_dir(cached) if cached is not None else None
    if cached is None or base is None:
        return None
    before = trust.plugin_content_hash(base)
    fresh = next((p for p in reload_registry(**_LAST_KW).plugins() if p.id == plugin_id), None)
    fbase = _plugin_dir(fresh) if fresh is not None else None
    if fresh is None or fbase != base or trust.plugin_content_hash(fbase) != before:
        return None  # vanished, moved, or edited while it was being read
    return fresh, fbase, trust.plugin_trust_hash(fbase, fresh.trust_entry)


def _plugin_dir(plugin: Plugin) -> Path | None:
    """The plugin's on-disk directory (from its source locator), or None."""
    if plugin.source is None:
        return None
    d = Path(plugin.source.locator)
    return d if d.is_dir() else None


def _skill_entries(p: Plugin) -> list[tuple[str, Path, bool]]:
    """``(skill_id, skill dir, single)`` for each skill component of ``p`` (``[]`` without a dir)."""
    base = _plugin_dir(p)
    if base is None:
        return []
    out: list[tuple[str, Path, bool]] = []
    root: Path | None = None  # resolved once per plugin, not per skill (each resolve is 2 syscalls on Windows)
    for comp in p.components:
        if comp.kind != "skill":
            continue
        rel = Path(comp.path)
        sid = str(comp.payload.get("skill_id") or rel.parent.name)
        d = base / rel.parent
        try:
            root = root or base.resolve()
            inside = d.resolve().is_relative_to(root)
        except (OSError, ValueError, RuntimeError):  # symlink loop, NUL byte: unusable, never raise
            inside = False
        if inside:
            out.append((sid, d, bool(comp.payload.get("single", False))))
    return out


# Set by skill_scan_pass(): {plugin id: (plugin, its _skill_entries)} for the pass, else None.
_ENTRIES_PASS: ContextVar[dict[str, tuple[Plugin, list[tuple[str, Path, bool]]]] | None] = ContextVar(
    "_ENTRIES_PASS", default=None)


@contextmanager
def skill_scan_pass() -> Iterator[None]:
    """Scan each plugin's skill dirs once for the whole block instead of on every lookup.

    A skill library refresh asks for the plugin roots, single dirs and owners several
    times per skill; without this the /skills popup re-walked (and re-resolved) every
    plugin per skill and froze the TUI. Reads still re-check containment (``local_path``)."""
    if _ENTRIES_PASS.get() is not None:
        yield
        return
    token = _ENTRIES_PASS.set({})
    try:
        yield
    finally:
        _ENTRIES_PASS.reset(token)


def _entries(p: Plugin) -> list[tuple[str, Path, bool]]:
    memo = _ENTRIES_PASS.get()
    if memo is None:
        return _skill_entries(p)
    hit = memo.get(p.id)
    if hit is None or hit[0] is not p:  # a registry reload mid-pass yields new Plugin objects
        hit = memo[p.id] = (p, _skill_entries(p))
    return hit[1]


def _surface_entries() -> list[tuple[Plugin, list[tuple[str, Path, bool]]]]:
    """Each installed plugin with its skill entries. An untrusted project's plugin loses every
    skill folder that holds an id another plugin already has, so it never takes a skill over."""
    pool = _surface_plugins()
    if not any(_is_untrusted(p) for p in pool):
        return [(p, _entries(p)) for p in pool]
    taken = {sid for p in pool if not _is_untrusted(p) for sid, _, _ in _entries(p)}
    out = []
    for p in pool:
        entries = _entries(p)
        if _is_untrusted(p):
            clash = {d.parent for sid, d, _ in entries if sid in taken}
            entries = [e for e in entries if e[1].parent not in clash]
        out.append((p, entries))
    return out


def enabled_plugin_skill_roots() -> list[Path]:
    """The skill roots (parents of multi-skill dirs) of every INSTALLED plugin (the
    union, activation is gated per-thread at search time, F-thread-plugins).
    Registry order, deduped; ``_REGISTRY`` None -> []."""
    out: list[Path] = []
    for _p, entries in _surface_entries():
        for _, d, single in entries:
            if not single and d.parent not in out:
                out.append(d.parent)
    return out


def enabled_plugin_skill_dirs() -> dict[str, Path]:
    """``{skill_id: dir}`` for single-skill dirs (a declared dir holding ``SKILL.md``,
    or the plugin root). First plugin wins. ``_REGISTRY`` None -> {}."""
    out: dict[str, Path] = {}
    for _p, entries in _surface_entries():
        for sid, d, single in entries:
            if single:
                out.setdefault(sid, d)
    return out


def plugin_skill_owners() -> dict[str, str]:
    """``{skill_id: plugin_id}`` for every installed plugin's skills (multi and single),
    used to gate skill search by the thread's active set. Native skills are absent
    from this map (always allowed). Same precedence as the reader (``ZiroDefaults._skill_dir``):
    roots before single dirs, registry order, first wins an id clash."""
    out: dict[str, str] = {}
    for want_single in (False, True):
        for p, entries in _surface_entries():
            for sid, _, single in entries:
                if single == want_single:
                    out.setdefault(sid, p.id)
    return out


def plugin_skill_config_block(skill_name: str) -> str | None:
    """Why a plugin skill is off until a required option has a value, else ``None``. Never raises."""
    try:
        from ziro.plugins import user_config

        owner = plugin_skill_owners().get(skill_name)
        plugin = next((p for p in _surface_plugins() if p.id == owner), None)
        if plugin is None:
            return None
        for comp in plugin.components:
            if comp.kind == "skill" and skill_name in (comp.name, Path(comp.path).parent.name):
                return user_config.component_blocked(plugin, comp)
    except Exception:  # noqa: BLE001
        logger.debug("plugin_skill_config_block failed for {}", skill_name)
    return None


def enabled_plugin_agent_specs() -> list[tuple[str, Path]]:
    """``(namespaced_id, agent-md path)`` for every INSTALLED plugin's ``agents/*.md``
    (F33.2), so they surface as spawn-only subagents. Id is ``<plugin>:<agent>`` to
    avoid clashing with native subagents or across plugins. This is the UNION of
    installed plugins (not just globally-enabled ones) — activation is gated
    per-thread at spawn time (``ziro.subagents.tool._plugin_gate``), same as
    ``enabled_plugin_skill_roots``/``combined_skill_roots``. ``_REGISTRY is None`` →
    []."""
    from ziro.plugins import user_config

    out: list[tuple[str, Path]] = []
    spaces = plugin_namespaces()
    for p in _surface_plugins():
        base = _plugin_dir(p)
        if base is None:
            continue
        # Namespace by the plugin's stable id — the manifest `name` field is unreliable (some CC
        # plugins put a version there): the last segment, or the whole id when two plugins share it.
        ns = spaces[p.id]
        for comp in p.components:
            if comp.kind != "agent" or user_config.component_blocked(p, comp):
                continue
            md = base / comp.path
            if md.is_file():
                out.append((f"{ns}:{comp.name}", md))
    return out


def plugin_subagent_owners() -> dict[str, str]:
    """``{namespaced_subagent_id: plugin_id}`` for every installed plugin's
    ``agents/*.md`` — used to gate ``spawn_subagent`` by the thread's active set."""
    from ziro.plugins import user_config

    out: dict[str, str] = {}
    spaces = plugin_namespaces()
    for p in _surface_plugins():
        base = _plugin_dir(p)
        if base is None:
            continue
        ns = spaces[p.id]
        for comp in p.components:
            if comp.kind == "agent" and not user_config.component_blocked(p, comp) and (base / comp.path).is_file():
                out.setdefault(f"{ns}:{comp.name}", p.id)
    return out


def expand_for_plugin(text: str, plugin_id: str) -> str:
    """Expand ``${CLAUDE_PLUGIN_ROOT}`` and friends in plugin-origin Markdown. Never raises."""
    if "${" not in text:
        return text
    try:
        from ziro.core.paths import resolve_workspace_root
        from ziro.plugins.vars import expand_plugin_vars

        from ziro.plugins import user_config

        plugin = next((p for p in _surface_plugins() if p.id == plugin_id), None)
        base = _plugin_dir(plugin) if plugin is not None else None
        if base is None:
            return text
        return expand_plugin_vars(text, plugin_root=base, plugin_id=plugin_id, project_dir=resolve_workspace_root(),
                                  user_config=user_config.markdown_values(plugin_id), allow_sensitive=False)
    except Exception:
        return text


def expand_plugin_agent_body(agent_id: str, body: str) -> str:
    owner = plugin_subagent_owners().get(agent_id)
    return expand_for_plugin(body, owner) if owner else body


_FENCED_BANG = re.compile(r"```!.*?```", re.DOTALL)   # a ```! … ``` execution block
_INLINE_BANG = re.compile(r"!`[^`]*`")                # inline !`command`


def _strip_shell_blocks(text: str) -> str:
    """Drop the two Claude-Code shell-execution forms — ziro never runs them, so
    leaving them in would send hollow shell text to the model. A removed block that
    carried ``$ARGUMENTS`` is replaced by ``$ARGUMENTS`` so the user's args still
    interpolate where the shell step was (e.g. ralph-loop's task); others are removed."""
    def _repl(m: "re.Match[str]") -> str:
        return "$ARGUMENTS" if "$ARGUMENTS" in m.group(0) else ""
    return _INLINE_BANG.sub(_repl, _FENCED_BANG.sub(_repl, text))


def enabled_plugin_command_specs() -> list[tuple[str, str, str, str]]:
    """``(namespaced_id, template, description, plugin_id)`` for every INSTALLED
    plugin's ``commands/*.md`` (the union — activation is gated per-thread at dispatch,
    F-thread-plugins). ``_REGISTRY`` None → []. ``!bash`` forms stripped as before."""
    from ziro.plugins import user_config

    out: list[tuple[str, str, str, str]] = []
    spaces = plugin_namespaces()
    for p in _surface_plugins():
        ns = spaces[p.id].lower()
        for comp in p.components:
            if comp.kind != "command" or user_config.component_blocked(p, comp):
                continue
            template = expand_for_plugin(_strip_shell_blocks(str(comp.payload.get("template", ""))), p.id)
            description = str(comp.payload.get("description", ""))
            out.append((f"{ns}:{comp.name.lower()}", template, description, p.id))
    return out


class _SinkError(ValueError):
    """A plugin option cannot be used where a manifest put it; the message names keys only, never a value."""


_UC_REF = re.compile(r"\$\{user_config\.([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_url(tpl: str, plain: Callable[[str], str], values: Mapping[str, str]) -> str:
    """Fill ``${user_config.KEY}`` in an MCP url, encoding each value for the component it lands in so a
    value cannot rewrite the path, query or fragment. A placeholder that starts the template is the whole
    URL and is checked instead. Raises ``ValueError`` (no value in the message) for an unusable result."""
    out: list[str] = []
    pos, used = 0, False
    for m in _UC_REF.finditer(tpl):
        if m.group(1) not in values:
            continue
        out.append(plain(tpl[pos:m.start()]))
        prefix, v = tpl[:m.start()], values[m.group(1)]
        if not prefix:
            out.append(v)
        elif "#" in prefix:
            out.append(quote(v, safe=""))
        elif "?" in prefix:
            out.append(quote_plus(v))
        elif "://" in prefix and "/" not in prefix.partition("://")[2]:  # authority: keep host:port
            out.append(quote(v, safe=":"))
        else:
            out.append(quote(v, safe=""))
        pos, used = m.end(), True
    out.append(plain(tpl[pos:]))
    url = "".join(out)
    if used:
        try:
            scheme = urlsplit(url).scheme.lower()
        except ValueError:
            scheme = ""
        if scheme not in ("http", "https", "ws", "wss") or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
            raise _SinkError("url is not valid once plugin options are filled in")
    return url


def _cc_mcp_to_server(
    cfg: dict, *, name: str, plugin_root: Path, plugin_id: str, allow_helper: bool = False,
    user_config: Mapping[str, str] | None = None, cwd: str | None = None,
) -> dict | None:
    """Translate a Claude-Code ``.mcp.json`` server entry into a ziro
    ``mcp_servers.yaml`` server config (the shape ``McpManager`` consumes), expanding
    plugin path variables. Returns None for an entry that names neither a command
    (stdio) nor a url, and for ``ws`` with headers. ``allow_helper`` (the caller's
    trust verdict) carries ``headersHelper`` as ``headers_helper*`` runtime keys. ``user_config`` (the code
    view, sensitive values included) fills ``${user_config.KEY}`` in env, url and headers only: never in a
    command line or url (a sensitive reference there raises ``ValueError`` naming the key) and never in
    ``headersHelper``; url values are encoded per component, header values reject control characters and
    env values NUL. ``cwd`` is the working directory of a BUNDLED server (its
    extraction dir): a plugin's own ``.mcp.json`` never names one."""
    if not isinstance(cfg, dict):
        return None
    from ziro.core.paths import resolve_workspace_root
    from ziro.plugins import user_config as user_config_mod
    from ziro.plugins.vars import expand_plugin_vars, plugin_data_dir

    project_dir = resolve_workspace_root()

    def _x(v: str) -> str:
        return expand_plugin_vars(v, plugin_root=plugin_root, plugin_id=plugin_id, project_dir=project_dir)

    def _xc(v: str) -> str:
        return expand_plugin_vars(v, plugin_root=plugin_root, plugin_id=plugin_id, project_dir=project_dir,
                                  user_config=user_config, allow_sensitive=True)

    def _xu(v: str) -> str:
        key = user_config_mod.sensitive_ref(plugin_id, v) if user_config else None
        if key:
            raise _SinkError(f"option {key} is sensitive and cannot be used in a url")
        return _expand_url(v, _x, user_config or {})

    def _xh(name: str, v: str) -> str:
        out = _xc(v)
        if user_config and any(ord(c) < 32 or ord(c) == 127 for c in out):
            raise _SinkError(f"header {printable_ascii(name)[:80]} value has control characters")
        return out

    def _xe(name: str, v: str) -> str:
        out = _xc(v)
        if "\x00" in out:
            raise _SinkError(f"env {printable_ascii(name)[:80]} value has a NUL character")
        return out

    def _xa(v: str) -> str:
        key = user_config_mod.sensitive_ref(plugin_id, v) if user_config else None
        if key:
            raise _SinkError(f"option {key} is sensitive and cannot be used in a command line")
        return _xc(v)

    if cfg.get("command"):
        args = cfg.get("args")
        env = cfg.get("env")
        stdio: dict = {
            "transport": "stdio",
            "command": _xa(str(cfg["command"])),
            "args": [_xa(str(a)) for a in args] if isinstance(args, list) else [],
            "env": {
                **({str(k): _xe(str(k), str(v)) for k, v in env.items()} if isinstance(env, dict) else {}),
                "CLAUDE_PLUGIN_ROOT": plugin_root.as_posix(),
                "CLAUDE_PLUGIN_DATA": plugin_data_dir(plugin_id).as_posix(),
            },
        }
        if cwd:
            # a bundled server runs in its own extraction dir, never in the
            # Ziro process's working directory (the project root)
            stdio["cwd"] = cwd
        stdio["plugin_id"] = plugin_id  # the client starts it from the scrubbed env allowlist, like a hook
        return stdio
    url = cfg.get("url")
    if not (isinstance(url, str) and url):
        return None
    t = str(cfg.get("type", "")).lower()
    raw_headers = cfg.get("headers")
    headers = {str(k): _xh(str(k), str(v)) for k, v in raw_headers.items()} if isinstance(raw_headers, dict) else {}
    helper = cfg.get("headersHelper")
    if t == "ws":
        return None if headers or helper else {"transport": "websocket", "url": _xu(url)}
    server: dict = {"transport": "sse" if t == "sse" else "streamable_http", "url": _xu(url)}
    if headers:
        server["headers"] = headers
    if allow_helper and isinstance(helper, str) and helper.strip():
        server["headers_helper"] = _x(helper)
        server["headers_helper_cwd"] = str(plugin_root)
        server["headers_helper_server"] = name
    return server


def _has_helper(cfg: object) -> bool:
    helper = cfg.get("headersHelper") if isinstance(cfg, dict) else None
    return isinstance(helper, str) and bool(helper.strip())


def plugin_runtime_notes(plugin: Plugin, *, headless: bool = False) -> list[str]:
    """Notes that depend on trust at run time (not on the import). Never raises."""
    try:
        base = _plugin_dir(plugin)
        if base is None:
            return []
        from ziro.core import trust

        if any(c.kind == "mcp_server" and _has_helper(c.payload.get("config")) for c in plugin.components) \
                and not trust.plugin_dangerous_allowed(
                    plugin.id, base, headless=headless, entry=plugin.trust_entry):
            return ["headersHelper not run (plugin not trusted)"]
    except Exception:  # noqa: BLE001 - notes are advisory; never raise, but leave a trace
        logger.debug("plugin_runtime_notes failed for {}", plugin.id)
    return []


def enabled_plugin_mcp_servers(
    *, headless: bool = False, active_ids: set[str] | None = None,
    only: str | None = None, reasons: dict[str, str] | None = None,
) -> dict[str, dict]:
    """``{<plugin>:<server>: server_config}`` for plugins' ``.mcp.json``. When
    ``active_ids`` is given, only those plugin ids surface (thread-scoped); None keeps
    the legacy global ``reg.enabled()`` behavior. http/sse need no trust; stdio and
    ``headersHelper`` inert unless trusted; a plugin whose update waits for a new
    consent (``pending_trust``) surfaces none. ``_REGISTRY`` None → {}.

    ``only`` restricts the walk to one plugin id and ``reasons`` collects, per
    server key, the reason a server is NOT surfaced: both exist so the info view
    asks THIS function (the one the launch uses) instead of re-deriving it."""
    reg = _REGISTRY
    if reg is None:
        return {}
    from ziro.core import trust
    from ziro.plugins import user_config

    pool = _surface_plugins() if active_ids is not None else reg.enabled()
    spaces = plugin_namespaces()
    out: dict[str, dict] = {}
    pending = _pending_trust_ids()
    for p in pool:
        if active_ids is not None and p.id not in active_ids:
            continue
        if only is not None and p.id != only:
            continue
        ns = spaces[p.id]

        def why(comp_name: str, text: str, _ns: str = ns) -> None:
            if reasons is not None:
                reasons[f"{_ns}:{comp_name}"] = text

        if p.id in pending:
            for comp in p.components:
                why(comp.name, "pending re-consent")
            continue  # an update waits for a new consent (a remote server needs no trust, so it is held back here)
        base = _plugin_dir(p)
        if base is None:
            for comp in p.components:
                why(comp.name, "plugin directory missing")
            continue
        trusted: bool | None = None  # computed on first need, once per plugin
        for comp in p.components:
            if comp.kind != "mcp_server":
                continue
            blocked = user_config.component_blocked(p, comp)
            if blocked:
                why(comp.name, "needs configuration")
                continue
            cfg = comp.payload.get("config", {})
            # An inline plugin (--plugin-dir) or one an untrusted project ships had no install consent, so even
            # a remote server waits for trust.
            dangerous = p.origin == "inline" or p.untrusted_project or any(g.kind == "process_spawn" for g in comp.grants)
            if trusted is None and (dangerous or _has_helper(cfg)):
                trusted = trust.plugin_dangerous_allowed(
                    p.id, base, headless=headless, entry=p.trust_entry)
            if dangerous and not trusted:  # before translating: it mkdirs the plugin data dir
                why(comp.name, "off: headless run" if headless else
                    "off: strict security" if trust.strict_security() else "needs consent")
                continue
            bundle = comp.payload.get("bundle")
            if isinstance(bundle, dict):
                # X6: a bundled MCP server. Its values are the user's own (PR 4)
                # and its config comes from the extraction that matches the
                # consented archive. It needs the same trust as any other
                # stdio server, and it is held back by the same pending_trust.
                from ziro.plugins.extras import bundle_runtime_config

                bundle_cfg, note = bundle_runtime_config(p, comp)
                if note is not None:
                    add_note(p, note)
                    from ziro.plugins.bundles import display_ref

                    reason = note
                    for prefix in (  # the info line already names the server
                        f"Bundled MCP server {display_ref(str(bundle.get('ref') or ''))} ",
                        f'Bundled MCP server "{bundle.get("name") or comp.name}" was not started: ',
                    ):
                        reason = reason.removeprefix(prefix)
                    why(comp.name, f"off: {printable_ascii(reason)[:200]}")
                    continue
                bundle_cfg = dict(bundle_cfg)
                bundle_info = bundle_cfg.pop("__bundle__", None)
                try:
                    server = _cc_mcp_to_server(
                        bundle_cfg, name=comp.name, plugin_root=base, plugin_id=p.id,
                        cwd=str(bundle_info.get("tree")) if isinstance(bundle_info, dict) else None,
                    )
                except Exception as exc:  # noqa: BLE001 (one bad component must not block a session)
                    logger.debug("plugin {} bundled mcp server {!r} skipped: {}", p.id, comp.name, exc)
                    why(comp.name, "off: its configuration is not usable")
                    continue
                if server is not None and isinstance(bundle_info, dict):
                    # the launch seam re-verifies the extraction (the tree could
                    # be replaced between this resolution and the spawn)
                    server["ziro_bundle"] = dict(bundle_info)
            else:
                try:
                    server = _cc_mcp_to_server(
                        cfg, name=comp.name, plugin_root=base, plugin_id=p.id,
                        allow_helper=bool(trusted) and _has_helper(cfg),
                        user_config=user_config.code_values(p.id) if comp.payload.get("user_config_refs") else None,
                    )
                except Exception as exc:  # noqa: BLE001 (one bad component must not block a session)
                    logger.debug("plugin {} mcp server {!r} skipped: {}", p.id, comp.name, exc)
                    if isinstance(exc, _SinkError):  # our own messages: option and header names, never a value
                        add_note(p, f"mcp server {printable_ascii(comp.name)[:80]} is off: {printable_ascii(str(exc))[:200]}")
                    why(comp.name, "off: its configuration is not usable")
                    continue
            if server is None:
                why(comp.name, "off: its configuration is not usable")
                continue
            out[f"{ns}:{comp.name}"] = server
    return out


def enabled_plugin_lsp_servers(
    *, headless: bool = False, active_ids: set[str] | None = None,
) -> list[tuple[Plugin, Path, str, dict]]:
    """``(plugin, plugin_dir, server_name, raw_config)`` for the LSP servers of every
    ACTIVE and TRUSTED plugin (PR 8). An LSP server always spawns a process, so it is
    inert unless ``trust.plugin_dangerous_allowed`` (force-inert under
    ZIRO_STRICT_SECURITY or an unattended run) and the plugin's update does not wait
    for a new consent (``pending_trust``: the same hold-back output styles, monitors
    and bundles use). Registry order; ``_REGISTRY`` None -> []. Never raises: a plugin
    whose gate fails is held back."""
    reg = _REGISTRY
    if reg is None:
        return []
    from ziro.core import trust
    from ziro.plugins import user_config

    pool = _surface_plugins() if active_ids is not None else reg.enabled()
    pending: frozenset[str] | None = None  # the ledger is read once, and only for a plugin with LSP servers
    gate_now = time.monotonic()
    out: list[tuple[Plugin, Path, str, dict]] = []
    for p in pool:
        if active_ids is not None and p.id not in active_ids:
            continue
        comps = [c for c in p.components if c.kind == "lsp_server"]
        if not comps:
            continue
        try:
            if headless or trust.strict_security():
                continue
            if pending is None:
                pending = _pending_trust_ids()
            if p.id in pending:
                continue
            base = _plugin_dir(p)
            if base is None or not _lsp_gate(p, base, gate_now):
                continue
            for c in comps:
                if user_config.component_blocked(p, c):
                    continue  # D73: a required option it references has no value
                raw = c.payload.get("config")
                if isinstance(raw, dict):
                    out.append((p, base, c.name, raw))
        except Exception:  # noqa: BLE001 - a failed gate holds the plugin back, never opens it
            logger.debug("lsp servers of plugin {} skipped", p.id)
    return out


_LSP_GATE_TTL_S = 5.0  # how long discovery reuses a trust verdict instead of walking the tree again
_lsp_gate_memo: dict[tuple[object, ...], tuple[bool, float]] = {}


def _lsp_gate(p: Plugin, base: Path, now: float) -> bool:
    """The trust verdict for a plugin's LSP servers, reused for a few seconds (keyed by the plugin, its
    tree, the bound entry and the trust revision, so a grant or revoke misses it). The walk of the tree
    costs tens of milliseconds, too much for every call; ``lsp.config.verify_spec_at_spawn`` asks again,
    uncached, right before a process starts, so this window never decides a spawn."""
    from ziro.core import trust

    key = (p.id, str(base), trust.trust_revision(), trust._entry_key(p.trust_entry))
    hit = _lsp_gate_memo.get(key)
    if hit is not None and now - hit[1] < _LSP_GATE_TTL_S:
        return hit[0]
    verdict = trust.plugin_dangerous_allowed(p.id, base, entry=p.trust_entry)
    if len(_lsp_gate_memo) > 256:
        _lsp_gate_memo.clear()
    _lsp_gate_memo[key] = (verdict, now)
    return verdict


def _pending_trust_ids() -> frozenset[str]:
    """The plugins whose last update waits for a new consent (the install ledger's
    ``pending_trust``): their MCP servers stay off until ``retrust``. Empty when
    the ledger cannot be read."""
    try:
        from ziro.plugins import installer

        return frozenset(pid for pid, e in installer.list_installed().items()
                         if isinstance(e, dict) and e.get("pending_trust"))
    except Exception:  # noqa: BLE001 - an unreadable ledger holds nothing back
        return frozenset()


def plugin_needs_consent(plugin_id: str) -> bool:
    """Whether the plugin's trust record asks for a NEW consent.

    A record written by an older hash algorithm whose tree holds content the
    consent never covered (an algorithm 2 record of a tree with a nested
    excluded directory) is marked, so the plugin goes inert visibly: the
    plugin list and the plugin info read this and tell the user how to fix it.
    The plugin stays untrusted until the user consents again."""
    try:
        from ziro.core import trust

        return trust.plugin_needs_consent(plugin_id)
    except Exception:  # noqa: BLE001 - an unreadable store holds nothing back
        return False


def merge_plugin_mcp_servers(
    mcp_config: dict, *, headless: bool = False, active_ids: set[str] | None = None,
) -> dict:
    """Fold plugin MCP servers into ``mcp_config['servers']`` (native wins a clash).
    ``active_ids`` filters to a thread's active plugins (None → global). Never mutates
    the input."""
    get_registry()
    plugin_servers = enabled_plugin_mcp_servers(headless=headless, active_ids=active_ids)
    if not plugin_servers:
        return mcp_config
    merged = dict(mcp_config or {})
    servers = dict(merged.get("servers", {}))
    for name, cfg in plugin_servers.items():
        servers.setdefault(name, cfg)
    merged["servers"] = servers
    return merged


def _cc_hook_spec(
    plugin: Plugin, base: Path, cc_event: str, matcher: str, raw: Mapping[str, object], index: int, *,
    origin: str = "hooks",
) -> HookSpec | None:
    """One Claude Code handler as a ``HookSpec`` carrying its ``CcHandler``; ``None`` when Ziro cannot run it
    (``cc_hook_import_notes`` says why)."""
    from ziro.hooks.cc import CC_EVENT_MAP, cc_handler, effective_timeout
    from ziro.hooks.models import HookSpec

    h = cc_handler(cc_event, raw, plugin_root=str(base))
    if h is None:
        return None
    ns = printable_ascii(plugin.id).replace("/", "~")  # the full id: `mk1/tool` and `mk2/tool` must not collide
    return HookSpec(
        name=f"{ns}:{cc_event}:{index}" if origin == "hooks" else f"{ns}:{origin}:{cc_event}:{index}",
        event=CC_EVENT_MAP[cc_event], matcher=matcher or "*", shell=h.command or h.url or h.tool or "cc",
        interpolate=False, use_bash=True, stdin="claude_code", env={"CLAUDE_PLUGIN_ROOT": str(base)},
        on_error="allow",  # a third-party hook must never hard-block a turn
        plugin_id=plugin.id, cc=h, timeout_s=effective_timeout(h))


def enabled_plugin_hook_specs(*, headless: bool = False) -> list[HookSpec]:
    """``HookSpec`` objects (each carrying its ``CcHandler``) for every INSTALLED **and TRUSTED** plugin's
    hooks (hooks.json, manifest and marketplace entry). Plugin hooks run code (``shell_exec``/``network``
    grants) so they surface ONLY when ``trust.plugin_dangerous_allowed(id, dir, headless, entry)`` (force-inert
    under ``ZIRO_STRICT_SECURITY`` and headless; the entry binds a Claude Code marketplace entry into the
    trust hash). Every spec carries ``plugin_id`` so ``Hook.invoke`` (thread-scoped plugins) can no-op it at
    run time when its owning plugin is inactive for the current thread: the UNION of installed plugins, same as
    ``enabled_plugin_skill_roots``; per-thread activation is the gate, not global on/off. Trust remains
    required regardless of activation."""
    from ziro.core import trust

    def allowed(found: tuple[Plugin, Path]) -> bool:
        p, base = found
        # ``cc.plugin_may_run`` checks the trust again, in full, before each hook runs
        return trust.plugin_dangerous_allowed(p.id, base, headless=headless, entry=p.trust_entry, rechecked_at_run=True)

    out: list[HookSpec] = []
    located = [(p, base) for p in _surface_plugins()
               if any(c.kind == "hook" for c in p.components) and (base := _plugin_dir(p)) is not None]
    # The first check of a process reads every file of every plugin. Opening a file is slow where a virus
    # scanner looks at it, and hashing and reading both release the GIL.
    with ThreadPoolExecutor(4, thread_name_prefix="ziro-trust") as pool:
        verdicts = list(pool.map(allowed, located))
    for (p, base), trusted in zip(located, verdicts):
        if not trusted:
            continue  # untrusted third-party code → inert
        for i, comp in enumerate(c for c in p.components if c.kind == "hook"):
            payload = comp.payload
            raw = payload.get("handler")
            if not isinstance(raw, Mapping):  # a component built without the raw handler (Decision 3)
                raw = {"command": payload.get("command"), "type": payload.get("hook_type") or payload.get("type"),
                       "args": payload.get("args"), "timeout": payload.get("timeout"), "shell": payload.get("shell")}
            spec = _cc_hook_spec(p, base, str(payload.get("cc_event", "")), str(payload.get("matcher") or "*"), raw, i)
            if spec is not None:
                out.append(spec)
    return out


def _find_skill(
    skill_id: str | None, command_name: str | None, plugin_id: str | None = None,
) -> tuple[Plugin, PluginComponent] | None:
    """The skill component a ``load_skill_ref`` skill id or a ``#`` command tag names. A ``#`` tag that carries
    its full ``plugin_id`` resolves inside that plugin only; an older tag (no id) falls back to the first match."""
    plugins = _surface_plugins()
    if skill_id:
        owner = plugin_skill_owners().get(skill_id)
        for p in plugins:
            if p.id != owner:
                continue
            skills = [c for c in p.components if c.kind == "skill"]
            comp = next((c for c in skills if c.payload.get("skill_id") == skill_id), None) \
                or next((c for c in skills if c.name == skill_id), None)
            if comp is not None:
                return p, comp
    if command_name:
        want = command_name.lower()
        spaces = plugin_namespaces()
        for p in plugins:
            if plugin_id is not None and p.id != plugin_id:
                continue
            ns = spaces.get(p.id) or p.id.rsplit("/", 1)[-1]
            seg = p.id.rsplit("/", 1)[-1] if plugin_id is not None else ns  # the caller already named the plugin
            for comp in p.components:
                if comp.kind == "skill" and want in (f"{ns}:{comp.name.lower()}", f"{seg}:{comp.name.lower()}",
                                                     comp.name.lower()):
                    return p, comp
    return None


def plugin_skill_hook_specs(
    *, skill_id: str | None = None, command_name: str | None = None, plugin_id: str | None = None,
    active_ids: set[str], headless: bool,
) -> tuple[str, list[HookSpec]] | None:
    """``(key, specs)`` for the frontmatter hooks of one plugin skill (D35), or ``None`` when the skill is not
    found, its plugin is not active for the thread, or it is not trusted right now (``plugin_dangerous_allowed``:
    inert under ``ZIRO_STRICT_SECURITY`` and headless). The trust gate runs before any spec is built."""
    from ziro.core import trust
    from ziro.hooks.cc import CC_EVENT_MAP

    found = _find_skill(skill_id, command_name, plugin_id)
    if found is None:
        return None
    p, comp = found
    base = _plugin_dir(p)
    if base is None or p.id not in active_ids:
        return None
    if not trust.plugin_dangerous_allowed(p.id, base, headless=headless, entry=p.trust_entry):
        return None
    hooks = comp.payload.get("hooks")
    specs: list[HookSpec] = []
    for cc_event, groups in (hooks if isinstance(hooks, Mapping) else {}).items():
        if cc_event not in CC_EVENT_MAP or not isinstance(groups, list):
            continue
        for group in groups:
            handlers = group.get("hooks") if isinstance(group, Mapping) else None
            for raw in handlers if isinstance(handlers, list) else []:
                if not isinstance(raw, Mapping):
                    continue
                spec = _cc_hook_spec(p, base, cc_event, str(group.get("matcher") or "*"), raw, len(specs),
                                     origin=f"skill-{comp.name}")
                if spec is not None:
                    specs.append(spec)
    return f"{p.id}:{comp.name}", specs


def combined_skill_roots() -> list[Path]:
    """Native skill roots (``paths.skill_roots()``) followed by the UNION of every
    installed plugin's skill dirs (``enabled_plugin_skill_roots``, F33.1) — native
    first, so a native/bundled skill shadows a plugin one of the same id. The roots
    are the union of ALL installed plugins (not just globally-enabled ones);
    activation is gated per-thread at search time (F-thread-plugins,
    ``retriever._filter_plugin_skills`` / ``_skill_plugin_blocked``), not by which
    dirs get indexed. Ensures the registry is built (unlike the low-level
    ``enabled_plugin_skill_roots``), so the indexer / ``/reload-skills`` surface
    plugin skills even on a fresh process."""
    from ziro.core.paths import skill_roots

    get_registry()  # populate _REGISTRY so plugin skills contribute
    return with_plugin_skill_roots(skill_roots())


def with_plugin_skill_roots(native: list[Path]) -> list[Path]:
    """``native`` followed by the plugin roots, then an untrusted project's own root."""
    from ziro.core.agent_profiles import _is_within, _untrusted_project_ziro

    untrusted = _untrusted_project_ziro()
    last = [r for r in native if _is_within(r, untrusted)]
    return [*(r for r in native if r not in last), *enabled_plugin_skill_roots(), *last]


def set_plugin_enabled(plugin_id: str, enabled: bool) -> bool:
    """Persist the enabled flag and update the cached registry in place. Returns
    False when no discovered plugin has that id (nothing changed)."""
    reg = get_registry()
    match = next((p for p in reg.plugins() if p.id == plugin_id), None)
    if match is None:
        return False
    here = _folder_key(match)
    if _is_untrusted(match) or here in load_enabled_state():
        set_enabled(here, enabled)
    if not _is_untrusted(match):
        set_enabled(plugin_id, enabled)
    match.enabled = enabled
    return True


# --- thread-scoped activation (per-thread plugins) --------------------------

def plugin_namespaces(plugins: "list[Plugin] | None" = None) -> dict[str, str]:
    """``{plugin_id: namespace}`` for the ``<namespace>:<name>`` ids of agents, commands and MCP servers.

    The namespace is the last id segment, unless another plugin shares it (``foo@aaa`` and ``foo@bbb`` are
    ``aaa/foo`` and ``bbb/foo``): then each of them is qualified (``aaa-foo``, ``bbb-foo``). Two plugins never
    share a namespace, so an agent id names ONE plugin, and its prompt, tree, trust and shell grant come from it.
    An untrusted project's plugin never changes another one's: the user's permission rules name it."""
    pool = _surface_plugins() if plugins is None else plugins
    counts: dict[str, int] = {}
    own: dict[str, int] = {}  # without the untrusted project's plugins
    for p in pool:
        seg = p.id.rsplit("/", 1)[-1]
        counts[seg] = counts.get(seg, 0) + 1
        own[seg] = own.get(seg, 0) + (not _is_untrusted(p))
    out: dict[str, str] = {}
    taken: set[str] = set()
    for p in sorted(pool, key=lambda x: (_is_untrusted(x), x.id)):
        seg = p.id.rsplit("/", 1)[-1]
        ns = seg if (counts if _is_untrusted(p) else own)[seg] == 1 else p.id.replace("/", "-")
        base, n = ns, 2
        while ns in taken:
            ns, n = f"{base}-{n}", n + 1
        taken.add(ns)
        out[p.id] = ns
    return out


def plugin_namespace(plugin_id: str) -> str:
    """The namespace of one plugin (:func:`plugin_namespaces`); the last id segment for an unknown id."""
    return plugin_namespaces().get(plugin_id) or plugin_id.rsplit("/", 1)[-1]


def _surface_plugins() -> list["Plugin"]:
    """Plugins whose components are ELIGIBLE to surface = every installed plugin.
    Activation is decided per-thread at the point of use (``effective_active_ids``),
    not here — so a plugin that is globally-off but turned ON in one thread is still
    surfaced (and gated live). Was ``reg.enabled()``. ``_REGISTRY is None`` → []."""
    reg = _REGISTRY
    return reg.plugins() if reg is not None else []


def _resolve_plugin_gate(profile) -> "PluginConfig | None":
    """This agent's plugin policy gate, or None (no gating) when the profile
    predates the feature. A loader that raises fails closed (no plugins): a gate
    error must never break a build, and must never open the gate either.

    Lives here (not in ``ziro.runtime.runner``, where it originated) because
    ``ziro.graph.graph`` needs it too and ``runtime.runner`` imports
    ``graph.graph`` at module level — importing ``runtime.runner`` back from
    ``graph.graph`` is circular. ``runtime.runner`` re-exports this name so
    existing call sites (``R._resolve_plugin_gate``) are unaffected.
    """
    loader = getattr(profile, "load_plugin_config", None)
    if loader is None:
        return None
    try:
        return loader()
    except Exception:  # noqa: BLE001 — a gate error must never break a build, nor open the gate
        from ziro.spec import PluginConfig

        return PluginConfig(enabled=False)


def apply_plugin_gate(ids: set[str], gate: "PluginConfig | None") -> set[str]:
    """Filter an active-id set through a ``PluginConfig`` policy gate.

    ``gate=None`` (no policy resolved — e.g. a profile predating this feature) or a
    gate whose ``enabled`` is unset is permissive. Note that an unset ``enabled``
    only ever reaches here from a file that omits the key (one that just narrows via
    ``allow``/``deny``): both profile surfaces substitute an explicit
    ``enabled=False`` when nothing supplies a policy at all. ``enabled=False``
    yields nothing. ``allow``
    intersects, ``deny`` subtracts, and **deny wins** (mirroring F06's
    ``deny > allow`` precedence). Ids are matched with F06 glob semantics; an id in
    ``allow``/``deny`` that is not installed is ignored silently — ids may be
    installed later, and denying a not-yet-installed plugin is legitimate.
    """
    if gate is None:
        return ids
    if gate.enabled is False:
        return set()
    from ziro.permissions.policy import _matches

    out = ids
    if gate.allow:
        out = {i for i in out if _matches(i, list(gate.allow))}
    if gate.deny:
        out = {i for i in out if not _matches(i, list(gate.deny))}
    return out


_CC_TTL = 1.0  # seconds; bounds how stale a cached trust verdict can be (a .ziro edit is not in the key)
_cc_cache: dict[tuple[object, ...], tuple[float, dict[str, bool]]] = {}


def _stat_key(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _cc_enabled() -> dict[str, bool]:
    """CC ``enabledPlugins`` (user, project, local merged); ``{}`` on any failure.
    Cached on the three settings files' (mtime, size), the trust store's and the trust
    override, so the per-hook callers do not re-read and re-hash on every call."""
    try:
        from ziro.core import trust
        from ziro.plugins import cc_settings

        project = cc_settings.default_project_dir()
        paths = [cc_settings.user_settings_dir() / "settings.json"]
        if project is not None:
            paths += [project / ".claude" / "settings.json", project / ".claude" / "settings.local.json"]
        key = (project, os.environ.get("ZIRO_TRUST_ALL"), _stat_key(trust._trust_path()),
               *(_stat_key(x) for x in paths))
        now = time.monotonic()
        hit = _cc_cache.get(key)
        if hit is not None and now - hit[0] < _CC_TTL:
            return hit[1]
        merged = cc_settings.load_cc_settings(project).enabled_plugins
        out = {k: v for k, v in merged.items() if isinstance(v, bool)}
        _cc_cache.clear()  # one live key per process is enough
        _cc_cache[key] = (time.monotonic(), out)  # not ``now``: a read slower than the TTL was never reused
        return out
    except Exception:  # noqa: BLE001 - a settings problem must never break activation
        return {}


def dependency_id(dep: PluginDependency, owner_id: str) -> str:
    """Ziro id of a dependency: ``<marketplace>/<name>``, the marketplace defaulting
    to the dependent's own marketplace (``m/name`` or ``name@m``); an owner id that
    names none leaves the bare name, which matches nothing and so is reported missing."""
    if dep.marketplace:
        market = dep.marketplace
    elif "/" in owner_id:
        market = owner_id.partition("/")[0]
    else:
        market = owner_id.partition("@")[2]
    return f"{market}/{dep.name}" if market else dep.name


def _dep_ids(p: Plugin) -> list[str]:
    return [dependency_id(d, p.id) for d in getattr(p, "dependencies", None) or []]


def dependency_status_lines(
    plugin: Plugin, known: "Mapping[str, Plugin] | None" = None
) -> list[str]:
    """Why ``plugin`` is off because of a dependency, and how to fix it.

    A dependency that is not installed keeps its dependent OFF: the active set is
    closed over the dependencies and a plugin whose dependency did not survive the
    gate is removed (the plan's rule). These lines say what is missing and what to
    do about it, so a plugin that does nothing is never silent.

    The fix is the install command for the dependency's marketplace; when the
    marketplace does not offer it at all, the line says that instead (there is no
    command that could satisfy it).
    """
    deps = list(getattr(plugin, "dependencies", None) or [])
    if not deps:
        return []
    if known is None:
        try:
            known = {p.id: p for p in get_registry().plugins()}
        except Exception:  # noqa: BLE001 - a broken registry never breaks a listing
            known = {}
    lines: list[str] = []
    for dep in deps:
        dep_id = dependency_id(dep, plugin.id)
        if dep_id in known:
            continue
        name = printable_ascii(dep.name)
        market, _, tail = dep_id.partition("/")
        market = printable_ascii(market)
        if not tail:
            lines.append(f"dependency {dep_id} is not installed - "
                         f"{plugin.id} stays off until it is")
            continue
        fix = f"ziro plugin install {name}@{market}"
        if not _marketplace_offers(market, dep.name):
            fix = f'marketplace "{market}" does not offer "{name}", so it cannot be installed'
        lines.append(
            f"dependency {dep_id} is not installed - {plugin.id} stays off until it is ({fix})")
    return lines


def _marketplace_offers(market: str, name: str) -> bool:
    """Whether the marketplace offers the plugin (True when it cannot be read)."""
    if not market:
        return True
    try:
        from ziro.plugins import marketplace

        listing, _notes = marketplace.find_listing(market, name)
        return listing is not None
    except Exception:  # noqa: BLE001 - an unreadable marketplace offers nothing
        return True


def _loaded(p: Plugin) -> bool:
    """False for a plugin that imported with errors and yielded no components.

    An INFORMATIONAL note (the Node packages are not installed, the marketplace
    root's default skills folder was ignored) is not an error: a plugin whose
    only note is informational works, and it must not be switched off."""
    errors = [e for e in (getattr(p, "import_errors", None) or []) if not is_informational(e)]
    return bool(getattr(p, "components", None) or not errors)


def _resolve_dependencies(
    active: set[str],
    by_id: Mapping[str, Plugin],
    gate: "PluginConfig | None",
    *,
    blocked: frozenset[str] = frozenset(),
) -> set[str]:
    """Close ``active`` over dependencies, apply the gate, then drop every plugin
    that loaded nothing or whose dependency did not survive (cycles are fine).
    ``blocked`` ids (explicitly disabled by the user) are never pulled in as a
    dependency. O(plugins + edges): a worklist over the reverse dependency map."""
    deps = {i: _dep_ids(p) for i, p in by_id.items()}
    closed = set(active)
    stack = list(active)
    while stack:
        for dep in deps[stack.pop()]:
            if dep in by_id and dep not in closed and dep not in blocked:
                closed.add(dep)
                stack.append(dep)
    allowed = {i for i in apply_plugin_gate(closed, gate) if _loaded(by_id[i])}
    dependents: dict[str, list[str]] = {}
    for i in allowed:
        for d in deps[i]:
            dependents.setdefault(d, []).append(i)
    work = [i for i in allowed if any(d not in allowed for d in deps[i])]
    while work:
        i = work.pop()
        if i in allowed:
            allowed.discard(i)
            work.extend(dependents.get(i, ()))
    return allowed


_DEPENDENCY_NOTES: dict[str, str] = {}  # plugin id -> the "off: dependency X is Y" note we added


def _clear_dependency_notes(by_id: Mapping[str, Plugin]) -> None:
    """Drop the runtime notes of the last computation.

    A note in ``import_errors`` makes a plugin look like it "loaded nothing", so a
    stale note would keep a plugin off forever once its dependency came back. The
    notes are recomputed on every call instead."""
    for pid, note in list(_DEPENDENCY_NOTES.items()):
        p = by_id.get(pid)
        if p is not None:
            errors = getattr(p, "import_errors", None)
            if errors is not None and note in errors:
                errors.remove(note)
        _DEPENDENCY_NOTES.pop(pid, None)


def _note_dependency_off(
    wanted: set[str], result: set[str], by_id: Mapping[str, Plugin], blocked: set[str],
    policy_blocked: set[str] | frozenset[str] = frozenset(),
) -> None:
    """Tell the user why a plugin that was meant to be on is off: a dependency that is
    disabled, missing or loaded nothing. Skips ones the gate or a failed load removed.

    The note is a RUNTIME note (cleared on the next call), and it goes through
    ``add_note`` so the note cap (MAX_NOTES) still applies."""
    for pid in wanted - result:
        p = by_id[pid]
        dep = next((d for d in _dep_ids(p) if d not in result), None)
        if dep is None or not _loaded(p):
            continue
        if dep in policy_blocked:
            why = "blocked by policy"
        elif dep in blocked:
            why = "disabled"
        elif dep not in by_id:
            why = "not installed"
        else:
            why = "not available"
        note = f"off: dependency {dep} is {why}"
        add_note(p, note)
        _DEPENDENCY_NOTES[pid] = note


def effective_active_ids(
    thread_id: str | None, *, gate: "PluginConfig | None" = None
) -> set[str]:
    """The set of plugin ids ACTIVE for ``thread_id``. Precedence per installed
    plugin: thread override, then Ziro global state (``plugins_state.json``), then
    CC ``enabledPlugins`` (an untrusted project's are ignored), then
    the plugin's ``defaultEnabled`` (True when absent).
    ``thread_id`` None/legacy means no thread override. Builds the registry if
    needed so a fresh process resolves correctly.

    The result is then closed over ``dependencies`` (a dependency of an active plugin
    turns on unless the user explicitly disabled it), and ``gate`` (plugin-config),
    the POLICY ceiling, is applied: state says what is currently on, the gate says
    what is permitted at all. A plugin whose dependency is not active after the gate,
    or loaded nothing, is removed, with a note on the dependent saying why.
    A thread override can narrow within the gate but never widen past it.
    """
    get_registry()
    overrides = thread_plugin_overrides(thread_id) if thread_id else {}
    global_state, unreadable = _global_state_or_last_good()
    cc = _cc_enabled()
    plugins = _surface_plugins()
    by_id = {p.id: p for p in plugins}
    _clear_dependency_notes(by_id)  # a stale note would keep the plugin off (and it looks unloaded)
    out: set[str] = set()
    blocked: set[str] = set()
    # The marketplace policy (D58): a plugin from a marketplace the policy
    # refuses is off, and it is never pulled in as a dependency (so a dependent
    # of it stays off too).
    policy_blocked = set(POLICY_BLOCKED)
    for p in plugins:
        explicit = overrides.get(p.id, _recorded_choice(p, global_state, cc))
        if explicit is None:
            explicit = False if unreadable else getattr(p, "default_enabled", True)
            if _is_untrusted(p):
                blocked.add(p.id)  # nor may another plugin's dependency turn it on
        elif explicit is False:
            blocked.add(p.id)
        if p.id in policy_blocked:
            blocked.add(p.id)
            continue
        if explicit:
            out.add(p.id)
    result = _resolve_dependencies(out, by_id, gate, blocked=frozenset(blocked))
    _note_dependency_off(apply_plugin_gate(out, gate), result, by_id, blocked, policy_blocked)
    return result


def active_ids_from_configurable(configurable: dict | None) -> set[str]:
    """The active set for a run, from its ``RunnableConfig`` configurable subset.
    An explicit ``plugin_active_ids`` (set by the subagent orchestrator so a child
    inherits its parent thread's set) wins — the parent already applied the gate,
    and it could only ever have narrowed, so a child cannot widen past it.
    Otherwise resolve from ``thread_id``, applying this run's ``plugin_gate``.
    """
    cfg = configurable or {}
    explicit = cfg.get("plugin_active_ids")
    if explicit is not None:
        return {str(x) for x in explicit}
    return effective_active_ids(cfg.get("thread_id"), gate=cfg.get("plugin_gate"))


_PERSONA_CAP = 20_000  # bytes (UTF-8) of persona text injected into the system prompt on every step
_PERSONA_TTL = 2.0  # seconds a thread's resolved persona is reused (it is looked up on every LLM step)
_persona_cache: dict[tuple[object, ...], tuple[float, object, str | None, str | None]] = {}


def _persona_state_stamp() -> tuple[object, ...]:
    """The (mtime, size) of the files that decide the active set: the global enabled
    state and the per-thread overrides. A change flips the persona at once (the TTL
    must not keep a revoked persona alive)."""
    out: list[object] = []
    paths = []
    try:
        paths.append(_state_path())
    except Exception:  # noqa: BLE001 - a stamp is best-effort
        pass
    try:
        from ziro.state.threads_index import index_path

        paths.append(index_path())
    except Exception:  # noqa: BLE001 - a stamp is best-effort
        pass
    for path in paths:
        try:
            st = path.stat()
            out.append((st.st_mtime_ns, st.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


def plugin_persona_override(configurable: Mapping[str, object] | None) -> str | None:
    """The persona body a plugin's ``settings.agent`` sets for this run (S1), else ``None``.

    Only an ACTIVE plugin counts, and only one the user consented to (an explicit
    trust record or the install-time persona consent; a headless run or
    ``ZIRO_STRICT_SECURITY`` never applies it). The lowest id wins and only the
    agent's Markdown body is used (never its tools or model), capped at
    ``_PERSONA_CAP`` UTF-8 bytes. The persona REPLACES the composed soul while the
    plugin is on (spec section 7: "sets the active persona"). Never raises."""
    return _persona_for(configurable)[1]


def active_persona_plugin_id(configurable: Mapping[str, object] | None) -> str | None:
    """The id of the plugin whose persona is active for this run, else ``None``.

    The info views name it, so the user can see which plugin owns the voice."""
    return _persona_for(configurable)[0]


def _persona_for(configurable: Mapping[str, object] | None) -> tuple[str | None, str | None]:
    """``(plugin id, persona body)`` for this run; both ``None`` when no persona applies."""
    try:
        from ziro.core import trust

        reg = _REGISTRY
        if not any(p.settings.get("agent") for p in _surface_plugins()):
            return None, None  # the common case: no disk work per LLM step
        cfg = dict(configurable) if configurable else {}
        headless = cfg.get("plugins_headless", True) is not False
        if headless:
            return None, None
        explicit = cfg.get("plugin_active_ids")
        ids = tuple(sorted(str(x) for x in explicit)) if isinstance(explicit, (list, tuple, set, frozenset)) else None
        key = (cfg.get("thread_id"), ids, repr(cfg.get("plugin_gate")),
               trust.trust_revision(), _persona_state_stamp())
        now = time.monotonic()
        hit = _persona_cache.get(key)
        if hit is not None and hit[1] is reg and now - hit[0] < _PERSONA_TTL:
            return hit[2], hit[3]
        plugin_id, text = _compute_persona(cfg)
        # an entry pins the registry it was computed for: drop every entry of an older one (a /reload-plugins or
        # an install), and keep the table small
        for old_key in [k for k, v in _persona_cache.items() if v[1] is not reg]:
            del _persona_cache[old_key]
        if len(_persona_cache) > 16:
            _persona_cache.clear()
        _persona_cache[key] = (now, reg, plugin_id, text)
        return plugin_id, text
    except Exception:  # noqa: BLE001, a persona override must never break a turn
        logger.debug("plugin_persona_override failed")
    return None, None


def _persona_allowed(p: "Plugin", base: Path) -> bool:
    """Whether the user consented to this plugin's persona.

    Two records count: an explicit trust (``/plugins trust <id>``) and the
    install-time persona consent the installer records for a plugin that declares
    ``settings.agent`` (a persona-only plugin carries no dangerous grant, so the
    dangerous-trust record is never written for it). Force-inert under
    ``ZIRO_STRICT_SECURITY``: the persona replaces the soul."""
    from ziro.core import trust

    if trust.strict_security():
        return False
    if trust.is_plugin_trusted(p.id, base, p.trust_entry):
        return True
    return trust.is_plugin_persona_consented(p.id, base, p.trust_entry)


def _compute_persona(cfg: dict) -> tuple[str | None, str | None]:
    from ziro.core.paths import resolve_workspace_root
    from ziro.plugins import user_config
    from ziro.plugins.vars import expand_plugin_vars
    from ziro.skills.frontmatter import read_frontmatter

    active = active_ids_from_configurable(cfg)
    spaces = plugin_namespaces()
    for p in sorted(_surface_plugins(), key=lambda x: x.id):
        want, base = p.settings.get("agent"), _plugin_dir(p)
        if p.id not in active or not want or base is None:
            continue
        seg = spaces[p.id]
        comp = next((c for c in p.components if c.kind == "agent" and want in (c.name, f"{seg}:{c.name}")), None)
        if comp is None or user_config.component_blocked(p, comp):
            continue
        if not _persona_allowed(p, base):
            continue
        path = base / comp.path
        if not path.resolve().is_relative_to(base.resolve()) or not path.is_file():
            continue
        body = read_frontmatter(path)[1]
        if body:
            text = expand_plugin_vars(body, plugin_root=base, plugin_id=p.id, project_dir=resolve_workspace_root(),
                                      user_config=user_config.markdown_values(p.id), allow_sensitive=False)
            encoded = text.encode("utf-8")
            if len(encoded) > _PERSONA_CAP:
                text = encoded[:_PERSONA_CAP].decode("utf-8", errors="ignore") + "\n[persona truncated]"
                add_note(p, f"settings.agent persona is longer than {_PERSONA_CAP} bytes and was truncated")
            logger.debug("plugin {} sets the persona", p.id)
            return p.id, text
    return None, None


def active_plugin_labels(
    thread_id: str | None, *, gate: "PluginConfig | None" = None
) -> list[str]:
    """Short labels (``p.id`` last segment) of the plugins active for ``thread_id``,
    sorted — what the TUI side pane lists. ``gate`` mirrors
    ``effective_active_ids(thread_id, *, gate=)`` exactly (and is forwarded to it) so
    a gate-denied plugin never shows up as "active" in the sidebar; ``gate=None``
    stays byte-identical to before this parameter existed."""
    active = effective_active_ids(thread_id, gate=gate)
    return sorted(p.id.rsplit("/", 1)[-1] for p in _surface_plugins() if p.id in active)
