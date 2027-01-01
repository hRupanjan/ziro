"""Cross-platform local file tools: read_file, grep, glob_files (read-only) plus
write_file, edit_file (F27, mutating).

Cross-platform (Windows + POSIX), no shelling out, so behavior is identical
everywhere. Read tools register under the ``fs`` namespace and the mutating
tools under ``fs_write`` in ``build_local_registry`` (so F06 can ``ask`` on
writes while reads stay ``allow``). Every path is resolved against
``WORKSPACE_ROOT`` (the project directory, F19a) and (when ``cfg.confine``)
refused if it escapes it. Two security layers sit on top of confinement:

- a **sensitive-path denylist** (``cfg.deny_paths``) that hard-refuses secrets,
  the agent's own policy config, and git internals for read AND write; and
- **.gitignore honoring** (``cfg.respect_gitignore``) so gitignored files can be
  listed (``glob_files``) but never read (``read_file`` refuses, ``grep`` skips)
  — respecting ``.gitignore`` at every directory level (``pathspec``).

Tools return strings and never raise, matching the ``web_fetch`` refusal pattern.
"""

from __future__ import annotations

import difflib
import fnmatch
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import pathspec
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool

from ziro.core.paths import WORKSPACE_ROOT, resolve_user_root
from ziro.fs.models import FsConfig
from ziro.io.media import MEDIA_KINDS, classify, describe, format_size, skill_hint

if TYPE_CHECKING:
    from ziro.io.attachments import AttachmentConfig


class _GitignoreOracle:
    """Answers "is this path gitignored?" honoring ``.gitignore`` at every
    directory level from the workspace root down to the file, with git's
    nearest-level-wins + negation semantics. Specs are cached per directory so a
    grep walk pays each ``.gitignore`` read once."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._cache: dict[Path, pathspec.PathSpec | None] = {}

    def _spec_for_dir(self, d: Path) -> pathspec.PathSpec | None:
        if d not in self._cache:
            gi = d / ".gitignore"
            spec: pathspec.PathSpec | None = None
            if gi.is_file():
                try:
                    lines = gi.read_text("utf-8", "replace").splitlines()
                    spec = pathspec.PathSpec.from_lines("gitignore", lines)
                except OSError:
                    spec = None
            self._cache[d] = spec
        return self._cache[d]

    def ignored(self, target: Path) -> bool:
        try:
            rel_to_root = target.relative_to(self.root)
        except ValueError:
            return False  # outside root → git has no opinion
        # Ancestor dirs shallow → deep (root, root/a, …, target.parent).
        chain = [self.root]
        cur = self.root
        for part in rel_to_root.parts[:-1]:
            cur = cur / part
            chain.append(cur)
        include: bool | None = None
        for d in chain:
            spec = self._spec_for_dir(d)
            if spec is None:
                continue
            rel = target.relative_to(d).as_posix()
            res = spec.check_file(rel)
            if res.include is not None:  # deeper level overrides shallower
                include = res.include
        return bool(include)


_WINDOWS = os.name == "nt"


def is_network_path(path: str) -> bool:
    r"""A UNC or device-namespace path (``\\host\share``, ``//host/share``,
    ``\\?\UNC\...``, ``\\?\GLOBALROOT\...``; only ``\\?\C:\``-style local
    drives pass). On Windows,
    even a stat of one opens an SMB session to that host and can leak the
    user's NTLM hash, so every caller refuses it before touching the
    filesystem. A mapped drive letter is the user's own choice and is not
    refused."""
    if not _WINDOWS:
        return False
    p = path.replace("/", "\\").upper()
    # Device namespace (\\?\, \\.\, \??\, \Device\): allow only a plain local
    # drive letter. An allowlist, so a form Windows reads but this check does
    # not (GLOBALROOT\Device\Mup, Volume{...}) is refused, never let through.
    for prefix in ("\\\\?\\", "\\\\.\\", "\\??\\"):
        if p.startswith(prefix):
            rest = p[len(prefix):]
            local = len(rest) >= 3 and "A" <= rest[0] <= "Z" and rest[1:3] == ":\\"
            # \\.\ paths are normalized, so ``..`` could climb past the drive
            # (\\.\C:\..\UNC\host); refuse it in every device form.
            return not local or ".." in rest.split("\\")
    return p.startswith("\\\\") or p.startswith("\\DEVICE\\")


def links_to_network(path: Path, _depth: int = 0) -> bool:
    """A symlink or junction on the way to ``path`` points at a network path.
    ``Path.resolve()`` would follow it and contact that host, so check each
    component with ``readlink`` (which never follows) first. Local links are
    followed here too, to catch a chain that ends on a share. Components that
    make up the project root are skipped: the user chose to run there, even if
    it is a link to a share."""
    if not _WINDOWS or _depth > 40:
        return _depth > 40
    if is_network_path(str(path)):
        return True  # never readlink a share: that contacts it like a stat
    parts = Path(os.path.abspath(path)).parts
    root = Path(os.path.abspath(WORKSPACE_ROOT)).parts
    start = len(root) + 1 if parts[:len(root)] == root else 1
    # ponytail: one readlink per component below the root on every fs call
    # (tens of microseconds each); cache per path if it ever shows in profiles.
    for i in range(start, len(parts) + 1):
        prefix = Path(*parts[:i])
        try:
            link = os.readlink(prefix)
        except (OSError, ValueError):
            continue  # not a link, or missing
        if is_network_path(link):
            return True
        nxt = Path(link) if Path(link).is_absolute() else prefix.parent / link
        return links_to_network(nxt.joinpath(*parts[i:]), _depth + 1)
    return False


def entry_links_to_network(entry: Path) -> bool:
    """For an entry a directory walk found (its parents already checked): it is
    a link whose chain ends on a share. One ``readlink`` for a plain entry."""
    if not _WINDOWS:
        return False
    try:
        os.readlink(entry)
    except (OSError, ValueError):
        return False  # not a link
    return links_to_network(entry)


def _glob_match(pattern: str, rel: str) -> bool:
    """``glob``-style match of a ``/``-separated relative path: ``*``, ``?`` and
    ``[...]`` stay within one segment (``fnmatch``, case-insensitive on Windows
    like ``glob``), ``**`` spans zero or more segments, dotfiles match
    (``include_hidden``). The pattern comes from the model, so no hand-built
    regex: ``fnmatch``'s own translation does not backtrack catastrophically,
    and ``**`` is a dynamic-programming table, O(segments x segments)."""
    segs = pattern.replace("\\", "/").split("/")
    pat = [s for i, s in enumerate(segs) if not (s == "**" and i and segs[i - 1] == "**")]
    path = rel.split("/")
    # ok[j]: pat[:i] matches path[:j], for the current i.
    ok = [True] + [False] * len(path)
    for seg in pat:
        if seg == "**":
            for j in range(1, len(path) + 1):
                ok[j] = ok[j] or ok[j - 1]
        else:
            ok = [False] + [ok[j - 1] and fnmatch.fnmatch(path[j - 1], seg)
                            for j in range(1, len(path) + 1)]
    return ok[-1]


def _denied_component(target: Path, cfg: FsConfig) -> str | None:
    """Return the deny glob that a component of ``target`` (a parent dir name or
    the filename) matches, or None. Security backstop: refuses secrets, the
    agent's own policy config, and git internals for BOTH read and write, even
    inside the workspace root."""
    from ziro.core.resources import effective_fs_deny_paths

    deny = effective_fs_deny_paths(cfg)  # security floor ∪ per-agent (extend-only)
    for part in target.parts:
        for pat in deny:
            if fnmatch.fnmatchcase(part, pat):
                return pat
    return "ZIRO_HOME" if _in_user_root(target) else None


def _in_user_root(target: Path) -> bool:
    """``target`` is Ziro's own home, and that home sits inside the workspace: keys, trust records and
    settings are then under the project, whatever the folder is called (#230). The patterns above match one
    name at a time, so they cannot say this. Case is ignored: a case-insensitive disk would let it through."""
    home = Path(str(resolve_user_root().resolve()).casefold())
    root = Path(str(WORKSPACE_ROOT.resolve()).casefold())
    # a home that IS the workspace, or holds it, would close the whole project
    return home != root and home.is_relative_to(root) and Path(str(target).casefold()).is_relative_to(home)


def _resolve(
    path: str,
    cfg: FsConfig,
    thread_id: str | None = None,
    workspace: "Path | None" = None,
) -> tuple[Path | None, str]:
    """Resolve ``path``. A ``tmp://`` path resolves against this thread's scratch
    dir (D6) — one anchor, confined there; everything else resolves against
    WORKSPACE_ROOT exactly as before. Returns (resolved, "") or (None, reason)."""
    from ziro.fs.scratch import is_scratch_uri, resolve_scratch_path

    if is_scratch_uri(path):
        if not cfg.scratch_enabled:
            return None, "[refused: scratchpad disabled for this agent]"
        if not thread_id:
            return None, "[refused: tmp:// needs a thread context]"
        return resolve_scratch_path(path, thread_id, workspace)

    if is_network_path(path):
        return None, f"[refused: network path: {path}]"
    root = WORKSPACE_ROOT.resolve()
    candidate = Path(path)
    target = candidate if candidate.is_absolute() else root / candidate
    if links_to_network(target):
        return None, f"[refused: network path: {path}]"
    target = target.resolve()
    if cfg.confine:
        try:
            target.relative_to(root)
        except ValueError:
            return None, f"[refused: path escapes project root: {path}]"
    if (pat := _denied_component(target, cfg)) is not None:
        return None, f"[refused: sensitive path (matched deny rule '{pat}'): {path}]"
    return target, ""


def resolve_project_path(path: str, cfg: FsConfig) -> tuple[Path | None, str]:
    """Public, thread-free ``_resolve`` for user-initiated references: project
    confinement, deny rules, symlink resolution. ``tmp://`` is not accepted."""
    return _resolve(path, cfg)


def is_denied(target: Path, cfg: FsConfig) -> bool:
    return _denied_component(target, cfg) is not None


def is_gitignored(target: Path, cfg: FsConfig) -> bool:
    """True when ``target`` (file or directory) is gitignored. A directory is
    tested through a child path so dir-only patterns (``build/``) match."""
    if not cfg.respect_gitignore:
        return False
    oracle = _GitignoreOracle(WORKSPACE_ROOT.resolve())
    probe = target / "_" if target.is_dir() else target
    return oracle.ignored(probe)


def read_refusal(path: Path, cfg: FsConfig) -> str:
    """Why ``read_file`` would not show ``path``, or "" when it would: the same steps (project
    confinement, deny floor on the REAL path, regular file, gitignore). For code that reads a path
    the model did not name, such as a location an LSP server answered with."""
    try:
        target, reason = _resolve(str(path), cfg)
        if target is None:
            return reason
        if not target.is_file():
            return f"[refused: not a regular file: {path}]"
        if is_gitignored(target, cfg):
            return f"[refused: gitignored file (listable, not readable): {path}]"
    except (OSError, RuntimeError, ValueError):  # a symlink loop, a NUL byte, an unreadable entry
        return f"[error: cannot resolve the path: {path}]"
    return ""


def _missing_file(path: str, target: Path, cfg: FsConfig) -> str:
    """The no-such-file error, plus near-named siblings. A bare miss left the
    agent guessing (a live eval reached for the shell to `ls` the folder)."""
    msg = f"[error: no such file: {path}]"
    parent = target.parent
    if not parent.is_dir():
        return msg
    try:
        names = sorted(
            c.name for c in parent.iterdir()
            if not entry_links_to_network(c) and c.is_file() and _denied_component(c, cfg) is None
        )
    except OSError:  # unreadable dir or entry (e.g. WinError 1920): plain miss
        return msg
    close = [n for n in names if Path(n).stem == target.stem]
    close += [n for n in difflib.get_close_matches(target.name, names, n=3, cutoff=0.6) if n not in close]
    if not close:
        return msg
    base = path.replace("\\", "/").rsplit("/", 1)
    prefix = base[0] + "/" if len(base) == 2 else ""
    return msg[:-1] + f"; did you mean: {', '.join(prefix + n for n in close[:3])}]"


def _turn_ctx(config: "RunnableConfig | None") -> "tuple[str | None, Path | None]":
    """Pull ``thread_id``/``workspace`` off the injected ``RunnableConfig``,
    tolerating ``config=None`` (direct tool invocation, tests, no turn context)."""
    if not config:
        return None, None
    c = config.get("configurable", {})
    ws = c.get("workspace")
    return c.get("thread_id"), (Path(ws) if ws else None)


def _looks_binary(data: bytes) -> bool:
    return b"\x00" in data


_BOM = "﻿"


def _uses_crlf(text: str) -> bool:
    """True when most line breaks in ``text`` are CRLF (a Windows checkout)."""
    crlf = text.count("\r\n")
    return crlf > 0 and crlf >= text.count("\n") - crlf


def _match_eol(existing: str, incoming: str) -> str:
    """Give ``incoming`` the line endings and BOM of the file it replaces.
    The model sees and writes LF (read_file splits lines), so a CRLF file
    rewritten verbatim would churn every line in the diff."""
    if _uses_crlf(existing) and "\r\n" not in incoming:
        incoming = incoming.replace("\n", "\r\n")
    if existing.startswith(_BOM) and not incoming.startswith(_BOM):
        incoming = _BOM + incoming
    return incoming


def make_fs_tools(cfg: FsConfig, attach_cfg: AttachmentConfig | None = None) -> list:
    """Build the cross-platform fs tools (read_file, grep, glob_files) bound to ``cfg``."""
    from ziro.io.attachments import AttachmentConfig, media_block

    acfg = attach_cfg or AttachmentConfig()

    def _gitignore() -> _GitignoreOracle | None:
        return _GitignoreOracle(WORKSPACE_ROOT.resolve()) if cfg.respect_gitignore else None

    def _read_text(
        path: str, offset: int | None, limit: int | None, config: RunnableConfig | None
    ) -> str:
        tid, ws = _turn_ctx(config)
        target, reason = _resolve(path, cfg, tid, ws)
        if target is None:
            return reason
        if not target.is_file():
            return _missing_file(path, target, cfg)
        gi = _gitignore()
        if gi is not None and gi.ignored(target):
            return f"[refused: gitignored file (listable, not readable): {path}]"
        raw = target.read_bytes()[: cfg.max_read_bytes]
        if _looks_binary(raw[:1024]):
            return f"[binary file: {path}]"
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

    @tool(response_format="content_and_artifact")
    def read_file(
        path: str,
        offset: int | None = None,
        limit: int | None = None,
        config: Annotated[RunnableConfig, InjectedToolArg] = None,  # type: ignore[assignment]  # langchain injects RunnableConfig only when annotated exactly RunnableConfig (not Optional); None default for direct .invoke() calls
    ) -> tuple[str, dict[str, object] | None]:
        """Read a file from the project. Text files return numbered lines
        (``lineno\tline``); ``offset`` is the 1-based first line (default 1),
        ``limit`` caps the lines returned. Images, audio, video and PDFs are
        attached for you to see when your model accepts them. Paths are relative
        to the project root."""
        tid, ws = _turn_ctx(config)
        target, _reason = _resolve(path, cfg, tid, ws)
        if target is None or not target.is_file():
            return _read_text(path, offset, limit, config), None
        gi = _gitignore()
        if gi is not None and gi.ignored(target):
            return _read_text(path, offset, limit, config), None
        kind = classify(target)
        if kind in MEDIA_KINDS:
            if not acfg.enabled:
                return f"[{kind} file: {path}; attachments are disabled for this agent]", None
            if not tid:
                return f"[{kind} file: {path}; media needs a thread context]", None
            root = WORKSPACE_ROOT.resolve()
            name = target.relative_to(root).as_posix() if target.is_relative_to(root) else path
            block, note = media_block(target, name, kind, tid, acfg)
            if block is None:
                return f"[{note}]", None
            return f"[{describe(block)}, attached below]", block
        if kind == "binary":
            hint = skill_hint(target.name)
            tail = f" Use the {hint} skill to read it." if hint else ""
            return f"[binary file: {path}, {format_size(target.stat().st_size)}.{tail}]", None
        return _read_text(path, offset, limit, config), None

    @tool
    def grep(
        pattern: str,
        path: str = ".",
        glob: str | None = None,
        output_mode: str = "content",
        case_insensitive: bool = False,
        config: Annotated[RunnableConfig, InjectedToolArg] = None,  # type: ignore[assignment]  # langchain injects RunnableConfig only when annotated exactly RunnableConfig (not Optional); None default for direct .invoke() calls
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
        tid, ws = _turn_ctx(config)
        base, reason = _resolve(path, cfg, tid, ws)
        if base is None:
            return reason
        if not base.exists():
            return f"[error: no such path: {path}]"

        root = WORKSPACE_ROOT.resolve()
        gi = _gitignore()

        def _iter_files() -> Iterator[Path]:
            from ziro.core.resources import effective_fs_deny_paths

            _deny = effective_fs_deny_paths(cfg)  # floor ∪ per-agent
            if base.is_file():
                # a single denied/gitignored file target still gets skipped
                if _denied_component(base, cfg) is None and not (gi and gi.ignored(base)):
                    yield base
                return
            for dirpath, dirnames, filenames in os.walk(base):
                # os.walk descends junctions on Windows; never into a share.
                dirnames[:] = [
                    d
                    for d in dirnames
                    if d not in cfg.ignore_dirs and d not in _deny
                    and not entry_links_to_network(Path(dirpath) / d)
                ]
                for fn in filenames:
                    if glob and not fnmatch.fnmatch(fn, glob):
                        continue
                    fp = Path(dirpath) / fn
                    if entry_links_to_network(fp):
                        continue  # resolve() would contact the share
                    try:
                        real = fp.resolve()  # read_bytes follows symlinks: check the target too
                    except OSError:
                        continue
                    if cfg.confine and not real.is_relative_to(root):
                        continue
                    if _denied_component(fp, cfg) is not None or _denied_component(real, cfg) is not None:
                        continue  # never read secrets / policy / git
                    if gi is not None and (gi.ignored(fp) or gi.ignored(real)):
                        continue  # gitignored → skipped by grep (never read)
                    yield fp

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
            real = fp.resolve()
            rel = (real.relative_to(root) if real.is_relative_to(root) else real).as_posix()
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
    def glob_files(
        pattern: str,
        path: str = ".",
        config: Annotated[RunnableConfig, InjectedToolArg] = None,  # type: ignore[assignment]  # langchain injects RunnableConfig only when annotated exactly RunnableConfig (not Optional); None default for direct .invoke() calls
    ) -> str:
        """Find files by glob pattern (e.g. ``**/*.py``, ``src/*.ts``) under
        ``path`` relative to the project root. Returns matching repo-relative
        paths sorted by modification time (newest first)."""
        from ziro.fs.scratch import is_scratch_uri

        if is_scratch_uri(path):
            return "[error: glob_files does not support tmp:// paths]"
        tid, ws = _turn_ctx(config)
        base, reason = _resolve(path, cfg, tid, ws)
        if base is None:
            return reason
        if not base.is_dir():
            return f"[error: not a directory: {path}]"
        root = WORKSPACE_ROOT.resolve()
        # Gitignored files remain listable here (by design); only the sensitive
        # denylist (secrets / policy / git internals) is hidden from listings.
        # Our own walk, not stdlib glob or Path.glob: neither can be stopped
        # from descending a junction or symlink to a share (on Windows that
        # contacts the host), and 3.11 Path.glob aborted on one unreadable entry
        # (WinError 1920 on a WSL symlink). os.walk skips OSError entries.
        # Symlinked dirs are followed like glob's ``**`` did, but only while
        # they stay inside the project root, and each real dir once.
        if Path(pattern).is_absolute():
            try:
                pattern = Path(pattern).relative_to(base).as_posix()
            except ValueError:
                return f"[no files matching {pattern!r}]"
        matches: list[tuple[Path, float]] = []
        seen: set[str] = set()
        for dirpath, dirnames, filenames in os.walk(base, followlinks=True):
            here = Path(dirpath)
            keep = []
            for d in dirnames:
                sub = here / d
                if d in cfg.ignore_dirs or entry_links_to_network(sub):
                    continue  # same pruning grep does; never into a share
                real_dir = os.path.realpath(sub)
                if real_dir in seen or not Path(real_dir).is_relative_to(root):
                    continue  # link cycle, or a link out of the project
                seen.add(real_dir)
                keep.append(d)
            dirnames[:] = keep
            for fn in filenames:
                p = here / fn
                if not _glob_match(pattern, p.relative_to(base).as_posix()) or entry_links_to_network(p):
                    continue
                try:
                    real = p.resolve()
                    if not p.is_file() or not real.is_relative_to(root):
                        continue
                    mtime = p.stat().st_mtime
                except OSError:
                    continue
                if _denied_component(p, cfg) is None and _denied_component(real, cfg) is None:
                    matches.append((real, mtime))
        matches.sort(key=lambda m: m[1], reverse=True)
        rels = [
            real.relative_to(root).as_posix()
            for real, _ in matches[: cfg.max_glob_results]
        ]
        if not rels:
            return f"[no files matching {pattern!r}]"
        body = "\n".join(rels)
        if len(matches) > cfg.max_glob_results:
            body += f"\n[...truncated at {cfg.max_glob_results} of {len(matches)} results...]"
        return body

    @tool
    def git_diff(
        path: str = ".",
        config: Annotated[RunnableConfig, InjectedToolArg] = None,  # type: ignore[assignment]  # langchain injects RunnableConfig only when annotated exactly RunnableConfig (not Optional); None default for direct .invoke() calls
    ) -> str:
        """Show the uncommitted changes under ``path`` (relative to the project
        root): ``git status --short``, then the unified diff of tracked files
        against HEAD (staged and unstaged). Read-only. New untracked files appear
        in the status only; read them with read_file."""
        tid, ws = _turn_ctx(config)
        base, reason = _resolve(path, cfg, tid, ws)
        if base is None:
            return reason
        return _git_diff(base, cfg)

    return [read_file, grep, glob_files, git_diff]


# A repo's own .git/config must not run anything: an fsmonitor hook runs on status,
# and external diff drivers / textconv filters run on diff.
_GIT_SAFE = ["-c", "core.fsmonitor=false", "-c", "core.quotepath=false"]


def _git_diff(base: Path, cfg: FsConfig) -> str:
    """Status and diff for ``base`` with every section about a denied path dropped,
    so a change to ``.env`` or a policy file is never shown (read_file refuses those)."""
    import subprocess

    root = WORKSPACE_ROOT.resolve()
    rel = base.relative_to(root).as_posix() if base != root else "."

    def git(*args: str) -> str:
        proc = subprocess.run(["git", *_GIT_SAFE, *args, "--", rel], cwd=root, capture_output=True,
                              text=True, errors="replace", timeout=60, check=False)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or f"git exited {proc.returncode}")
        return proc.stdout

    try:
        status = git("status", "--short")
        diff = git("diff", "HEAD", "--no-color", "--no-ext-diff", "--no-textconv")
    except FileNotFoundError:
        return "[error: git is not installed]"
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        return f"[error: git failed: {exc}]"

    def shown(p: str) -> bool:
        return _denied_component((root / p).resolve(), cfg) is None

    lines = [ln for ln in status.splitlines() if shown(ln[3:].split(" -> ")[-1].strip('"'))]
    sections = [s for s in re.split(r"(?m)^(?=diff --git )", diff) if s]
    kept = [s for s in sections if not s.startswith("diff --git ")
            or shown(s.split("\n", 1)[0].rsplit(" b/", 1)[-1].strip('"'))]
    out = "\n".join(lines) + ("\n\n" + "".join(kept) if kept else "")
    if not out.strip():
        return f"[no uncommitted changes under {rel}]"
    if len(out) > cfg.max_read_bytes:
        out = out[: cfg.max_read_bytes] + f"\n[...truncated at {cfg.max_read_bytes} bytes; narrow `path`...]"
    return out


def make_fs_write_tools(cfg: FsConfig) -> list:
    """Build the mutating fs tools (write_file, edit_file) bound to ``cfg``.

    Registered under the ``fs_write`` namespace so the F06 permission gate can
    ``ask`` (HITL) on every write while leaving read tools on ``allow``. Both
    reuse ``_resolve`` for project-root confinement and never raise.
    """

    @tool
    def write_file(
        path: str,
        content: str,
        overwrite: bool = True,
        config: Annotated[RunnableConfig, InjectedToolArg] = None,  # type: ignore[assignment]  # langchain injects RunnableConfig only when annotated exactly RunnableConfig (not Optional); None default for direct .invoke() calls
    ) -> str:
        """Create or replace a UTF-8 text file under the project root. Writes
        ``content`` verbatim — no shell, no quoting. PREFER THIS over
        ``run_shell`` with ``python -c`` or shell heredocs for creating scripts,
        configs, reports, or data files. Parent directories are created. Set
        ``overwrite=False`` to refuse an existing file.

        For THROWAWAY files that should not land in the user's repo — build
        intermediates, generated scripts, scratch drafts on the way to a PDF or
        doc — write to a ``tmp://<name>`` path instead of a repo path. ``tmp://``
        maps to a per-thread scratch dir outside the project; ``run_shell`` sees
        it via ``$ZIRO_SCRATCH``. Run such a script by path from the project root
        (``python "$ZIRO_SCRATCH/build.py"``), not after ``cd``-ing into scratch,
        so the files it writes land in the project. Use a normal repo path only
        for files the user keeps."""
        if not cfg.allow_write:
            return "[refused: file writing disabled for this agent]"
        tid, ws = _turn_ctx(config)
        target, reason = _resolve(path, cfg, tid, ws)
        if target is None:
            return reason
        if target.exists() and target.is_dir():
            return f"[error: path is a directory: {path}]"
        if target.exists() and not overwrite:
            return f"[refused: file exists (overwrite=False): {path}]"
        if target.is_file():
            try:
                content = _match_eol(target.read_bytes().decode("utf-8"), content)
            except (OSError, UnicodeDecodeError):
                pass  # unreadable or non-UTF-8 old file: write content as given
        data = content.encode("utf-8")
        if len(data) > cfg.max_write_bytes:
            return (
                f"[refused: {len(data)} bytes exceeds "
                f"max_write_bytes={cfg.max_write_bytes}]"
            )
        from ziro.fs.scratch import is_scratch_uri

        if is_scratch_uri(path) and tid:
            from ziro.core.resources import scratch_setting
            from ziro.fs.scratch import scratch_size_bytes

            max_scratch = scratch_setting(cfg, "max_scratch_bytes")
            if scratch_size_bytes(tid, ws) + len(data) > max_scratch:
                return (
                    f"[refused: scratch write would exceed max_scratch_bytes="
                    f"{max_scratch}]"
                )
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # Atomic: write a temp sibling then replace, so a failure never leaves
            # a half-written file in place.
            tmp = target.with_name(target.name + ".da-tmp")
            tmp.write_bytes(data)
            tmp.replace(target)
        except OSError as exc:
            return f"[error: could not write {path}: {exc}]"
        return f"[wrote {len(data)} bytes to {path}]"

    @tool
    def edit_file(
        path: str,
        old: str,
        new: str,
        count: int = 1,
        config: Annotated[RunnableConfig, InjectedToolArg] = None,  # type: ignore[assignment]  # langchain injects RunnableConfig only when annotated exactly RunnableConfig (not Optional); None default for direct .invoke() calls
    ) -> str:
        """Replace an exact substring ``old`` with ``new`` in a UTF-8 text file.
        Default replaces the first occurrence; ``count<=0`` replaces all. ``old``
        must match exactly; when ``count==1`` it must be unique. Use for surgical
        edits instead of rewriting the whole file."""
        if not cfg.allow_write:
            return "[refused: file writing disabled for this agent]"
        tid, ws = _turn_ctx(config)
        target, reason = _resolve(path, cfg, tid, ws)
        if target is None:
            return reason
        if not target.is_file():
            return f"[error: no such file: {path}]"
        if old == "":
            return "[refused: `old` must be a non-empty string]"
        raw = target.read_bytes()
        if _looks_binary(raw[:1024]):
            return f"[refused: binary file: {path}]"
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            # A lossy decode would rewrite every undecodable byte as U+FFFD.
            return f"[refused: not valid UTF-8, editing would corrupt it: {path}]"
        occurrences = text.count(old)
        if occurrences == 0 and "\r\n" in text and "\n" in old and "\r\n" not in old:
            # read_file shows CRLF files with LF breaks, so a multi-line `old`
            # copied from it carries LF. Match it in the file's own endings.
            old = old.replace("\n", "\r\n")
            new = new.replace("\r\n", "\n").replace("\n", "\r\n")
            occurrences = text.count(old)
        if occurrences == 0:
            return f"[error: `old` not found in {path}]"
        if count == 1 and occurrences > 1:
            return (
                f"[refused: `old` matches {occurrences}x in {path}. Make it unique "
                f"or pass count<=0 to replace all]"
            )
        replaced = occurrences if count <= 0 else min(count, occurrences)
        text = text.replace(old, new) if count <= 0 else text.replace(old, new, count)
        data = text.encode("utf-8")
        if len(data) > cfg.max_write_bytes:
            return (
                f"[refused: result {len(data)} bytes exceeds "
                f"max_write_bytes={cfg.max_write_bytes}]"
            )
        try:
            tmp = target.with_name(target.name + ".da-tmp")
            tmp.write_bytes(data)
            tmp.replace(target)
        except OSError as exc:
            return f"[error: could not edit {path}: {exc}]"
        return f"[edited {path}: replaced {replaced} occurrence(s)]"

    return [write_file, edit_file]
