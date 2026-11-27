"""Turning a ``sandbox:`` section into one command's boundary (F53).

``build_policy`` is the single place the built-in lists live: the workspace and
scratch write roots, the write denies inside the workspace, and the read denies
outside it (credential directories and the user root's state). ``render_srt_settings``
turns a policy into srt's JSON, and ``write_settings`` stores that JSON
content-addressed under the user root, outside every write root, so a sandboxed
command can neither read nor replace its own policy.

``process_scratch`` is the scratch a command gets when it has no thread (for
example a one-off ``-p`` call): a private ``mkdtemp`` under the user's scratch
root, made once per process. A predictable name in a shared temp directory
could be created by another user first and would then become a write root.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import tempfile
import threading
import time
from pathlib import Path

from ziro.core.paths import scratch_root
from ziro.sandbox.config import SandboxConfig
from ziro.sandbox.models import SandboxPolicy

# Every child of the user root is read-denied except USER_ROOT_READABLE: these
# are the ones that may appear after a policy was built, so a new one cannot
# change the settings file's hash (and the project scratch) until it next runs.
USER_ROOT_DENY = frozenset({
    ".env",
    "sandbox",
    "trusted.json",
    "custom_providers.json",
    "cache_salt",
    "data",
    "agents",
    "settings.yaml",
    "sessions",
    "projects",
    "projects.json",
    "users.json",
    "models",
})
# Installed releases (``versions/``), the shims (``bin/``), user-layer skills and
# plugin scripts (plugins run through ``run_shell``) stay readable.
USER_ROOT_READABLE = frozenset({"versions", "bin", "skills", "plugins"})

# Secret files inside the workspace, relative to its root: unreadable, and
# unwritable. A seatbelt ``denyRead`` does not deny a write into a write root,
# so each pattern needs its own write deny. srt reads a plain-string entry as a
# pattern and a ``{"path", "literal": true}`` entry as a name; on Linux it drops
# a glob write pattern (bwrap binds concrete paths), where the read deny's mask
# is what keeps the file itself.
SECRET_FILE_GLOBS = (
    "**/.env",
    "**/.env.*",
    "**/*.pem",
    "**/*.key",
    "**/id_rsa*",
    "**/id_ed25519*",
)

_SETTINGS_TTL_S = 7 * 24 * 60 * 60  # stale settings files are swept after a week
_swept = False
_process_scratch: Path | None = None
_scratch_lock = threading.Lock()


def _within(child: Path, parent: Path) -> bool:
    return child == parent or child.is_relative_to(parent)


def _resolved(value: Path | str) -> Path:
    return Path(value).resolve()


_GLOB_CHARS = "*?["


def _resolved_entry(workspace: Path, entry: str) -> str:
    """One configured deny entry, made absolute.

    A ``~`` is expanded and a relative entry is joined onto ``workspace``. srt
    expands a glob against the command's cwd (spec 4.3), so a pattern would
    silently protect a different path from a subdirectory: the literal prefix is
    resolved and the pattern itself is kept (``sub/*.txt`` becomes
    ``<workspace>/sub/*.txt``). An entry that cannot be expanded is kept as
    written, which srt then resolves itself.
    """
    try:
        raw = Path(entry).expanduser()
    except (KeyError, RuntimeError):  # an unknown ``~user``: leave the text alone
        raw = Path(entry)
    if not raw.is_absolute():
        raw = workspace / raw
    text = str(raw)
    cut = min((text.find(char) for char in _GLOB_CHARS if char in text), default=-1)
    if cut < 0:
        return str(raw.resolve())
    head = text[:cut]
    index = head.rfind(os.sep)
    if index < 0:
        return text
    directory = Path(head[:index] or os.sep).resolve()
    return str(directory / (head[index + 1:] + text[cut:]))


def _present_children(user_root: Path) -> list[str]:
    try:
        return [entry.name for entry in user_root.iterdir()]
    except OSError:  # a missing or unreadable user root has no children to deny
        return []


def build_policy(
    cfg: SandboxConfig,
    *,
    root: Path,
    scratch: Path | None,
    data_dir: Path,
    user_root: Path,
    home: Path,
) -> SandboxPolicy:
    """One command's policy. Every path is absolute and resolved.

    ``scratch`` is ``None`` when the caller has no thread scratch; it is never an
    empty path, which would resolve to the command's cwd and become a write root.
    """
    workspace = _resolved(root)
    scratch_dir = _resolved(scratch) if scratch is not None else None
    home = _resolved(home)
    user_root = _resolved(user_root)
    data = _resolved(data_dir)

    write_roots: list[Path] = [workspace]
    if scratch_dir is not None:
        write_roots.append(scratch_dir)
    write_roots.extend(_resolved(p) for p in cfg.extra_write_roots)

    deny_write: list[str] = [
        str(workspace / ".git" / "hooks"),
        str(workspace / ".git" / "config"),
        # A submodule keeps its own hooks under ``.git/modules/<name>/hooks``,
        # which is not beneath ``.git/hooks``; denying the modules store keeps a
        # planted hook out of the next git command that runs there (F53 task 5:
        # ``test_write_git_modules_hooks_fails``).
        str(workspace / ".git" / "modules"),
        str(workspace / ".github"),
        str(workspace / ".ziro"),
        # Ziro reads ``<root>/.claude/settings.json`` and
        # ``.claude/settings.local.json`` (an ``enabledPlugins`` entry turns a
        # plugin on, and its hooks and MCP servers run on the host) and
        # ``.claude/skills``. srt's own mandatory denies cover only
        # ``.claude/commands`` and ``.claude/agents``, relative to the command's
        # cwd, so the workspace root needs its own deny.
        str(workspace / ".claude"),
    ]
    # The data directory is per-workspace in a project and the dev checkout's
    # ``./data``, both inside a write root; the installed no-project one is
    # under the user root, which is outside every write root.
    if any(_within(data, write_root) for write_root in write_roots):
        deny_write.append(str(data))
    deny_write.extend(_resolved_entry(workspace, entry) for entry in cfg.deny_write)
    # The secret files the read list denies, denied for writing as well: the
    # workspace is a write root, so nothing else stops an overwrite on macOS.
    deny_write.extend(str(workspace / pattern) for pattern in SECRET_FILE_GLOBS)

    # ``*.tmp`` and ``*.lock`` are covered by globs below, so their creation must
    # not change the settings hash (a new temp or lock file is not a new policy).
    present = [
        name for name in _present_children(user_root)
        if not (fnmatch.fnmatch(name, "*.tmp") or fnmatch.fnmatch(name, "*.lock"))
    ]
    children = sorted((set(present) | USER_ROOT_DENY) - USER_ROOT_READABLE)
    deny_read: list[str] = [
        str(home / ".ssh"),
        str(home / ".aws"),
        str(home / ".gnupg"),
        str(home / ".netrc"),
        str(home / ".kube"),
        str(home / ".docker" / "config.json"),
        str(home / ".config" / "gh"),
        *(str(user_root / name) for name in children),
        str(user_root / "plugins" / "data"),
        str(user_root / "plugins" / "config.json*"),
        str(user_root / "*.tmp"),
        str(user_root / "*.lock"),
        *(str(workspace / pattern) for pattern in SECRET_FILE_GLOBS),
        *(_resolved_entry(workspace, entry) for entry in cfg.deny_read),
    ]

    return SandboxPolicy(
        write_roots=tuple(str(path) for path in write_roots),
        deny_write=tuple(deny_write),
        deny_read=tuple(deny_read),
        network=cfg.network,
        allowed_domains=tuple(cfg.allowed_domains),
    )


def _write_entry(entry: str, workspace: str) -> dict[str, object] | str:
    """One ``denyWrite`` entry, in the reading srt gives it.

    A pattern goes as a plain string, the only spelling srt reads as one; a
    path that names one thing is marked literal, so a name holding ``*``,
    ``?`` or ``[`` is never taken for a pattern. Only the part below the
    workspace counts: a metacharacter in the workspace path itself is a name,
    not a pattern.
    """
    below = entry[len(workspace):] if workspace and _within(Path(entry), Path(workspace)) else entry
    if any(char in below for char in _GLOB_CHARS):
        return entry
    return {"path": entry, "literal": True}


def render_srt_settings(policy: SandboxPolicy) -> dict[str, object]:
    """The srt JSON document for ``policy``.

    Write roots are literal paths, and so is every write deny that names one
    path. A write deny that IS a pattern stays a plain string: macOS enforces
    it in the seatbelt profile, while Linux drops a glob write pattern (bwrap
    binds concrete paths), where the matching read deny masks the file instead.
    Read rules stay patterns (srt expands them on both OSes).
    ``network.deniedDomains`` is not policy-derived, but srt 0.0.83's schema
    requires it to be present and refuses the whole file without it.
    """
    domains = list(policy.allowed_domains) if policy.network == "allowlist" else []
    return {
        "network": {"allowedDomains": domains, "deniedDomains": []},
        "filesystem": {
            "allowWrite": [{"path": path, "literal": True} for path in policy.write_roots],
            "denyWrite": [
                _write_entry(entry, policy.write_roots[0] if policy.write_roots else "")
                for entry in policy.deny_write
            ],
            "denyRead": list(policy.deny_read),
        },
    }


def write_settings(settings: dict[str, object], user_root: Path) -> Path:
    """Store ``settings`` under ``<user root>/sandbox/<sha256>.json`` and return it.

    Content-addressed: an existing file with the same bytes is never rewritten;
    its mtime is refreshed so a policy still in use is not swept as stale.
    Written through a private temp file and ``os.replace`` so a reader never
    sees a partial document.
    """
    directory = _resolved(user_root) / "sandbox"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    content = (json.dumps(settings, sort_keys=True, indent=2) + "\n").encode("utf-8")
    path = directory / f"{hashlib.sha256(content).hexdigest()}.json"

    global _swept
    if not _swept:
        _swept = True
        _sweep_stale(directory)

    if path.exists():
        # Refresh the mtime: a policy still in use must not look stale to
        # another process's one-time sweep, which would delete it between this
        # call and the spawn that reads it.
        try:
            os.utime(path)
        except OSError:
            pass  # cosmetic: the file is there and readable either way
    else:
        fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=".settings-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    return path


def _sweep_stale(directory: Path) -> None:
    """Remove settings files older than a week. Best effort, once per process."""
    deadline = time.time() - _SETTINGS_TTL_S
    try:
        entries = list(directory.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.name.startswith(".") or not entry.name.endswith(".json"):
            continue
        try:
            if entry.stat().st_mtime < deadline:
                entry.unlink()
        except OSError:
            continue


def process_scratch() -> Path:
    """This process's scratch for commands that have no thread, created once."""
    global _process_scratch
    with _scratch_lock:
        if _process_scratch is None:
            _process_scratch = Path(tempfile.mkdtemp(dir=scratch_root(), prefix="sandbox-"))
        return _process_scratch
