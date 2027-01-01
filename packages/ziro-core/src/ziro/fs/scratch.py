"""The ``tmp://`` scratchpad: a thread-scoped ephemeral dir under platform temp.

The agent writes ``tmp://draft.tex``; this maps the prefix to
``<scratch root>/<key>/<thread>/draft.tex`` and confines within it — one anchor per
call (D6), and the real location stays an implementation detail the model cannot
leak. The root is private to this user (``paths.scratch_root``, #223). GC sweeps whole
``<scratch root>/*/*`` thread dirs older than a TTL; the pre-#223 shared ``<temp>/ziro``
is never swept (it may hold another user's files) and is left to the OS temp cleaner.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import time
from pathlib import Path

from loguru import logger

from ziro.core.paths import resolve_scratch_dir, scratch_root

SCRATCH_PREFIX = "tmp://"


def _under_scratch_root(path: Path) -> bool:
    """Defense in depth before any rmtree: ``path`` is a real (not linked) dir strictly
    inside the scratch root, wherever its links point."""
    try:
        if path.is_symlink():
            return False
        link = scratch_root()
        # a root linked by another user (scratch_root refuses links, this guards a race) is never swept
        if link.is_symlink() and hasattr(os, "getuid") and link.lstat().st_uid != os.getuid():
            return False
        root = link.resolve()
        return root != path.resolve() and path.resolve().is_relative_to(root)
    except OSError:
        return False


def is_scratch_uri(path: str) -> bool:
    return path.startswith(SCRATCH_PREFIX)


def resolve_scratch_path(
    uri: str, thread_id: str, workspace: Path | None = None
) -> tuple[Path | None, str]:
    """Map ``tmp://<rel>`` to a real path confined to this thread's scratch dir.
    Returns ``(path, "")`` or ``(None, reason)`` on escape."""
    from ziro.fs.tools import is_network_path, links_to_network

    rel = uri[len(SCRATCH_PREFIX):] if is_scratch_uri(uri) else uri
    base = resolve_scratch_dir(thread_id, workspace).resolve()
    # An absolute rel replaces base in the join; never resolve a share.
    if is_network_path(rel) or links_to_network(base / rel):
        return None, f"[refused: network path: {uri}]"
    target = (base / rel).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None, f"[refused: path escapes scratch dir: {uri}]"
    return target, ""


def scratch_size_bytes(thread_id: str, workspace: Path | None = None) -> int:
    base = resolve_scratch_dir(thread_id, workspace)
    if not base.is_dir():
        return 0
    return sum(f.stat().st_size for f in base.rglob("*") if f.is_file())


def clear_thread_scratch(thread_id: str, workspace: Path | None = None) -> int:
    """Delete this thread's scratch dir; return bytes removed."""
    base = resolve_scratch_dir(thread_id, workspace)
    if not base.is_dir() or not _under_scratch_root(base):
        return 0
    size = scratch_size_bytes(thread_id, workspace)
    shutil.rmtree(base, ignore_errors=True)
    return size


def gc_sweep(ttl_days: int) -> int:
    """Delete ``<scratch root>/*/*`` thread dirs whose mtime is older than
    ``ttl_days``, then each workspace dir older than that which is empty. Returns the number
    of thread dirs removed. Never raises. Pre-#223 raw-name dirs
    age out here too; nothing else deletes them, as their name may belong to another thread."""
    cutoff = time.time() - ttl_days * 86400
    removed = 0
    try:
        for key_dir in scratch_root().iterdir():
            if not key_dir.is_dir():
                continue
            try:  # read before the sweep: removing a thread dir renews the time
                stale = key_dir.stat().st_mtime < cutoff
            except OSError:
                continue
            for thread_dir in key_dir.iterdir():
                if not thread_dir.is_dir():
                    continue
                try:
                    if thread_dir.stat().st_mtime < cutoff and _under_scratch_root(thread_dir):
                        shutil.rmtree(thread_dir, ignore_errors=True)
                        removed += 1
                except OSError:
                    continue
            if stale:  # not one another process just made, before its first thread dir
                with contextlib.suppress(OSError):  # in use: not empty, so it stays
                    key_dir.rmdir()
    except OSError as exc:
        logger.warning("scratch gc sweep failed: {}", exc)
    return removed
