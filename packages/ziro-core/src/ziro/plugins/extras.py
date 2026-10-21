"""Plugin extras: the ``bin/`` directories of trusted, active plugins (D53).

Decision 2 of the PR 6 plan: :func:`plugin_bin_dirs` returns, in registry order,
``<plugin>/bin`` for every plugin that has a ``bin/`` directory on disk, is
active for this run and passes the trust gate. It is inert unless
``plugins_headless`` is explicitly ``False`` (D66: a missing key means
headless, so the default is fail-closed).

The trust gate and the active set come first: the containment walk (the second
full walk of the plugin tree) only runs for the plugins that survive them.

Containment: the consent says "``bin/`` appended to PATH", so a ``bin/`` that
reaches outside the plugin tree (a symlink out of the tree, a symlinked
directory that holds one) is refused, and a ``bin/`` that IS a symlink must
resolve to a direct child of the plugin root (never the root itself). The trust
hash skips every file that resolves outside the plugin root, so an
out-of-tree target would be unhashed code on PATH.

A ``bin/`` whose path holds the path separator is skipped (with a debug log):
a PATH entry that holds the separator is split by the shell into two entries,
and the second one is relative (resolved against the command's cwd instead of
the plugin tree).

Import-light: nothing from ``ziro.tools``, ``ziro.graph``, ``ziro.webfetch`` or
``ziro.plugins.discovery`` is imported at module level. Every import this
module needs is done inside the function, so importing ``extras`` never pulls
in the plugin registry (or the graph) by itself.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from loguru import logger


def _resolved(path: Path) -> Path | None:
    """The resolved path, or None when it cannot be resolved (symlink loop)."""
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _tree_is_contained(directory: Path, root: Path) -> bool:
    """True when every entry under ``directory`` resolves inside ``root``.

    Symlinked DIRECTORIES are followed (a ``bin/`` can reach an out-of-tree
    file through one), with a visited set of the resolved paths so a symlink
    loop cannot spin forever. A symlink loop inside the tree is fine (its
    target was checked already), a symlink that leaves the tree is not.

    The walk is iterative (an explicit stack), so a very deep tree cannot
    raise a ``RecursionError`` here.
    """
    stack = [directory]
    visited: set[Path] = set()
    while stack:
        current = stack.pop()
        real = _resolved(current)
        if real is None or not real.is_relative_to(root):
            return False
        if real in visited:
            continue  # a symlink loop: the target was already checked
        visited.add(real)
        try:
            with os.scandir(current) as it:
                entries = sorted(it, key=lambda entry: entry.name)
        except OSError:  # pragma: no cover - an unreadable bin/ is not usable anyway
            return False
        for entry in entries:
            path = Path(entry.path)
            try:
                is_dir = entry.is_dir(follow_symlinks=True)
            except OSError:
                return False
            if is_dir:
                stack.append(path)
                continue
            target = _resolved(path)
            if target is None or not target.is_relative_to(root):
                return False
    return True


def _bin_is_contained(base: Path, bin_dir: Path) -> bool:
    """True when everything ``bin_dir`` can reach stays inside the plugin tree.

    The trust hash skips every file that resolves outside the plugin root (D15),
    so a symlink in ``bin/`` pointing out of the tree would put unhashed code
    on PATH. Such a ``bin/`` is refused (fail-closed). A symlink that stays
    inside the tree is hashed like any other file, so it is honoured.

    A ``bin/`` that is itself a symlink must point at its OWN directory inside
    the plugin tree (a direct child of the plugin root): a ``bin`` that
    resolves to the plugin root itself would put the whole tree on PATH, which
    is wider than the consent (``bin/`` appended to PATH).

    Every entry under ``bin/`` is resolved, symlinked directories included, so
    a ``bin/`` that reaches out of the tree through a symlinked directory is
    refused too.
    """
    root = _resolved(base)
    if root is None:
        return False
    target = _resolved(bin_dir)
    if target is None or not target.is_relative_to(root):
        return False
    if target == root or target.parent != root:
        # a bin/ that is a symlink offers its own directory, never the plugin
        # root and never a directory deeper in the tree
        return False
    if not target.is_dir():
        return False
    return _tree_is_contained(target, root)


def bin_path_is_safe(path: str) -> bool:
    """Whether a plugin ``bin/`` dir may be offered to the shell as a PATH entry.

    A PATH entry that holds the path separator is SPLIT by the shell into two
    entries, and the second one is relative (resolved against the command's cwd
    instead of the plugin tree). Such a dir is skipped, never split. The same
    guard covers every surface that puts a plugin dir on a PATH (the ``bin/``
    export of ``run_shell`` and the monitor's own environment)."""
    return os.pathsep not in path


def plugin_bin_dirs(configurable: Mapping[str, object]) -> list[str]:
    """D53: bin/ of every plugin active for this run AND trusted, registry order.
    Inert unless ``plugins_headless`` is explicitly False (fail-closed).

    A plugin whose update waits for a new consent (the install ledger's
    ``pending_trust``) offers no bin dir, exactly like PR 5's MCP path. Never
    raises: the PATH of a shell call must never depend on it.
    """
    try:
        if configurable.get("plugins_headless", True) is not False:
            return []
        from ziro.core import trust
        from ziro.plugins import discovery

        # A cold process has to resolve the plugins too: the registry is built
        # on first use, like the other runtime surfaces do (the MCP servers).
        discovery.get_registry()
        active = discovery.active_ids_from_configurable(dict(configurable))
        pending = discovery._pending_trust_ids()
        out: list[str] = []
        for p in discovery._surface_plugins():
            if p.id not in active or p.id in pending:
                continue
            base = discovery._plugin_dir(p)
            if base is None:
                continue
            bin_dir = base / "bin"
            if not bin_dir.is_dir():
                continue
            # ponytail: plugin_content_hash walks the plugin tree on every shell call, but
            # only for plugins that ship bin/. Cache by (id, tree mtime) if latency shows it.
            if not trust.plugin_dangerous_allowed(p.id, base, headless=False, entry=p.trust_entry):
                continue
            if not _bin_is_contained(base, bin_dir):
                continue
            path = str(bin_dir)
            if not bin_path_is_safe(path):
                # A PATH entry that holds the separator is SPLIT by the shell into
                # two entries, and the second one is relative (resolved against the
                # command's cwd instead of the plugin tree). The dir is skipped,
                # never split.
                logger.debug(
                    "the plugin bin/ dir of {} is not on the PATH: its path holds "
                    "the path separator", p.id,
                )
                continue
            out.append(path)
        return out
    except Exception:  # noqa: BLE001 - the PATH must never break a shell call
        logger.debug("plugin_bin_dirs failed", exc_info=True)
        return []
