"""Plugin extras: the ``bin/`` directories of trusted, active plugins (D53).

Decision 2 of the PR 6 plan: :func:`plugin_bin_dirs` returns, in registry order,
``<plugin>/bin`` for every plugin that has a ``bin/`` directory on disk, is
active for this run and passes the trust gate. It is inert unless
``plugins_headless`` is explicitly ``False`` (D66: a missing key means
headless, so the default is fail-closed).

Import-light: nothing from ``ziro.tools``, ``ziro.graph``, ``ziro.webfetch`` or
``ziro.plugins.discovery`` is imported at module level. Every import this
module needs is done inside the function, so importing ``extras`` never pulls
in the plugin registry (or the graph) by itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path


def _resolved(path: Path) -> Path | None:
    """The resolved path, or None when it cannot be resolved (symlink loop)."""
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _bin_is_contained(base: Path, bin_dir: Path) -> bool:
    """True when everything ``bin_dir`` can reach stays inside the plugin tree.

    The trust hash skips every file that resolves outside the plugin root (D15),
    so a symlink in ``bin/`` pointing out of the tree would put unhashed code
    on PATH. Such a ``bin/`` is refused (fail-closed). A symlink that stays
    inside the tree is hashed like any other file, so it is honoured.
    """
    root = _resolved(base)
    if root is None:
        return False
    target = _resolved(bin_dir)
    if target is None or not target.is_relative_to(root):
        return False
    try:
        entries = list(bin_dir.rglob("*"))
    except OSError:  # pragma: no cover - an unreadable bin/ is not usable anyway
        return False
    for entry in entries:
        if not entry.is_symlink():
            continue
        resolved = _resolved(entry)
        if resolved is None or not resolved.is_relative_to(root):
            return False
    return True


def plugin_bin_dirs(configurable: Mapping[str, object]) -> list[str]:
    """D53: bin/ of every plugin active for this run AND trusted, registry order.
    Inert unless ``plugins_headless`` is explicitly False (fail-closed)."""
    if configurable.get("plugins_headless", True) is not False:
        return []
    from ziro.core import trust
    from ziro.plugins import discovery

    candidates = []
    for p in discovery._surface_plugins():
        base = discovery._plugin_dir(p)
        if base is None:
            continue
        bin_dir = base / "bin"
        if not bin_dir.is_dir():
            continue
        if not _bin_is_contained(base, bin_dir):
            continue
        candidates.append((p, base, bin_dir))
    if not candidates:
        return []
    active = discovery.active_ids_from_configurable(dict(configurable))
    # ponytail: plugin_content_hash walks the plugin tree on every shell call, but
    # only for plugins that ship bin/. Cache by (id, tree mtime) if latency shows it.
    return [
        str(bin_dir)
        for p, base, bin_dir in candidates
        if p.id in active
        and trust.plugin_dangerous_allowed(p.id, base, headless=False, entry=p.trust_entry)
    ]
