"""Cross-platform local file tools: read_file, grep, glob_files.

Pure stdlib (pathlib, re, os, fnmatch) — no new dependency, no shelling out, so
behavior is identical on Windows and POSIX. Registered under the ``fs`` namespace
in ``build_local_registry``. Every path is resolved against ``PROJECT_ROOT`` and
(when ``cfg.confine``) refused if it escapes the repo. Tools return strings and
never raise, matching the ``web_fetch`` refusal pattern.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Iterator
from pathlib import Path

from langchain_core.tools import tool

from app.core.paths import PROJECT_ROOT
from app.fs.models import FsConfig


def _resolve(path: str, cfg: FsConfig) -> tuple[Path | None, str]:
    """Resolve ``path`` against PROJECT_ROOT. Returns (resolved, "") or
    (None, reason) when confinement is on and the path escapes the root."""
    root = PROJECT_ROOT.resolve()
    candidate = Path(path)
    target = candidate if candidate.is_absolute() else root / candidate
    target = target.resolve()
    if cfg.confine:
        try:
            target.relative_to(root)
        except ValueError:
            return None, f"[refused: path escapes project root: {path}]"
    return target, ""


def _looks_binary(data: bytes) -> bool:
    return b"\x00" in data


def make_fs_tools(cfg: FsConfig) -> list:
    """Build the cross-platform fs tools (read_file, grep, glob_files) bound to ``cfg``."""

    @tool
    def read_file(path: str, offset: int | None = None, limit: int | None = None) -> str:
        """Read a UTF-8 text file from the project and return numbered lines
        (``lineno\\tline``). ``offset`` is the 1-based first line (default 1);
        ``limit`` caps the number of lines returned. Use to inspect source,
        configs, or docs by path relative to the project root."""
        target, reason = _resolve(path, cfg)
        if target is None:
            return reason
        if not target.is_file():
            return f"[error: no such file: {path}]"
        raw = target.read_bytes()[: cfg.max_read_bytes]
        if _looks_binary(raw[:1024]):
            return f"[binary file not shown: {path}]"
        text = raw.decode("utf-8", "replace")
        lines = text.splitlines()
        start = max(1, offset or 1)
        count = limit if limit is not None else cfg.max_read_lines
        window = lines[start - 1 : start - 1 + count]
        numbered = "\n".join(f"{start + i}\t{ln}" for i, ln in enumerate(window))
        truncated = (start - 1 + count) < len(lines)
        if truncated:
            numbered += (
                f"\n[...truncated: showing lines {start}-{start + len(window) - 1} "
                f"of {len(lines)}...]"
            )
        if not numbered:
            return f"[empty file: {path}]"
        return numbered

    @tool
    def grep(
        pattern: str,
        path: str = ".",
        glob: str | None = None,
        output_mode: str = "content",
        case_insensitive: bool = False,
    ) -> str:
        """Search file contents by regular expression under ``path`` (a directory
        or file, relative to the project root). ``glob`` filters filenames (e.g.
        ``*.py``). ``output_mode`` is ``content`` (``file:line:text``), ``files``
        (matching paths), or ``count`` (per-file counts). Skips binary files and
        ignored dirs (.git, node_modules, …)."""
        flags = re.IGNORECASE if case_insensitive else 0
        try:
            rx = re.compile(pattern, flags)
        except re.error as exc:
            return f"[error: invalid pattern: {exc}]"
        base, reason = _resolve(path, cfg)
        if base is None:
            return reason
        if not base.exists():
            return f"[error: no such path: {path}]"

        root = PROJECT_ROOT.resolve()

        def _iter_files() -> Iterator[Path]:
            if base.is_file():
                yield base
                return
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = [d for d in dirnames if d not in cfg.ignore_dirs]
                for fn in filenames:
                    if glob and not fnmatch.fnmatch(fn, glob):
                        continue
                    yield Path(dirpath) / fn

        content_hits: list[str] = []
        file_hits: list[str] = []
        counts: dict[str, int] = {}
        capped = False
        for fp in _iter_files():
            try:
                data = fp.read_bytes()
            except OSError:
                continue
            if _looks_binary(data[:1024]):
                continue
            rel = fp.resolve().relative_to(root).as_posix()
            n = 0
            for i, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
                if rx.search(line):
                    n += 1
                    if output_mode == "content":
                        content_hits.append(f"{rel}:{i}:{line}")
                        if len(content_hits) >= cfg.max_grep_matches:
                            capped = True
                            break
            if n:
                file_hits.append(rel)
                counts[rel] = n
            if capped:
                break

        if output_mode == "files":
            body = "\n".join(file_hits)
        elif output_mode == "count":
            body = "\n".join(f"{f}:{c}" for f, c in counts.items())
        else:
            body = "\n".join(content_hits)
            if capped:
                body += f"\n[...truncated at {cfg.max_grep_matches} matches...]"
        return body or f"[no matches for {pattern!r}]"

    @tool
    def glob_files(pattern: str, path: str = ".") -> str:
        """Find files by glob pattern (e.g. ``**/*.py``, ``src/*.ts``) under
        ``path`` relative to the project root. Returns matching repo-relative
        paths sorted by modification time (newest first)."""
        base, reason = _resolve(path, cfg)
        if base is None:
            return reason
        if not base.is_dir():
            return f"[error: not a directory: {path}]"
        root = PROJECT_ROOT.resolve()
        matches = [p for p in base.glob(pattern) if p.is_file()]
        matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        rels = [
            p.resolve().relative_to(root).as_posix()
            for p in matches[: cfg.max_glob_results]
        ]
        if not rels:
            return f"[no files matching {pattern!r}]"
        body = "\n".join(rels)
        if len(matches) > cfg.max_glob_results:
            body += f"\n[...truncated at {cfg.max_glob_results} of {len(matches)} results...]"
        return body

    return [read_file, grep, glob_files]
