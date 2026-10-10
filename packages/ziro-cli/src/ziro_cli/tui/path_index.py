# ziro_cli/tui/path_index.py
"""Project paths for the ``@`` picker.

``git ls-files --cached --others --exclude-standard`` gives the list with git's
own ignore semantics (nested .gitignore, negation, global excludes). Outside a
repo, or without git, an ``os.walk`` with the fs tools' gitignore oracle stands
in. Both drop ``deny_paths``. In memory only; rebuilt lazily when stale, on a
worker thread (output is captured, never printed)."""

from __future__ import annotations

import fnmatch
import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from ziro.fs.models import FsConfig

CAP = 50_000
TTL_S = 5.0


def _git_files(root: Path) -> list[str] | None:
    try:
        res = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "ls-files", "--cached", "--others",
             "--exclude-standard", "-z"],
            cwd=root, capture_output=True, timeout=10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    return [p for p in res.stdout.decode("utf-8", "replace").split("\0") if p]


def _walk_files(root: Path, fs_cfg: FsConfig, keep: Callable[[str], bool]) -> list[str]:
    from ziro.fs.tools import entry_links_to_network, is_gitignored

    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        # os.walk descends junctions on Windows; never into a share.
        dirnames[:] = [d for d in dirnames
                       if d not in fs_cfg.ignore_dirs and not entry_links_to_network(here / d)
                       and not is_gitignored(here / d, fs_cfg)]
        for fn in filenames:
            p = here / fn
            rel = p.relative_to(root).as_posix()
            if keep(rel) and not is_gitignored(p, fs_cfg):
                out.append(rel)
        if len(out) >= CAP:
            break
    return out


def list_project_paths(root: Path, fs_cfg: FsConfig) -> list[str]:
    from ziro.core.resources import effective_fs_deny_paths

    deny = effective_fs_deny_paths(fs_cfg)
    ignore = set(fs_cfg.ignore_dirs)

    def keep(rel: str) -> bool:
        parts = rel.split("/")
        if any(p in ignore for p in parts[:-1]):
            return False
        return not any(fnmatch.fnmatchcase(p, pat) for p in parts for pat in deny)

    files = _git_files(root)
    if files is None:
        files = _walk_files(root, fs_cfg, keep)
    files = sorted(f for f in files if keep(f))
    dirs = sorted({"/".join(f.split("/")[:i]) + "/"
                   for f in files for i in range(1, f.count("/") + 1)})
    return (dirs + files)[:CAP]


def rank(paths: list[str], query: str, limit: int = 50) -> list[str]:
    """Fuzzy score, then basename hit, then shorter path.
    ponytail: linear scan per keystroke; fine to ~50k paths, prefilter if it lags."""
    if not query:
        return [p for p in paths if p.rstrip("/").count("/") == 0][:limit]
    from textual.fuzzy import Matcher

    matcher = Matcher(query)
    q = query.lower()
    scored: list[tuple[float, int, int, str]] = []
    for p in paths:
        score = matcher.match(p)
        if score > 0:
            base = p.rstrip("/").rsplit("/", 1)[-1].lower()
            scored.append((-score, 0 if q in base else 1, len(p), p))
    scored.sort()
    return [s[-1] for s in scored[:limit]]


class PathIndex:
    def __init__(self, root: Path, fs_cfg: FsConfig) -> None:
        self.root = root
        self.fs_cfg = fs_cfg
        self.paths: list[str] = []
        self._built_at = 0.0

    def stale(self) -> bool:
        return time.monotonic() - self._built_at > TTL_S

    def rebuild(self) -> None:
        self.paths = list_project_paths(self.root, self.fs_cfg)
        self._built_at = time.monotonic()
