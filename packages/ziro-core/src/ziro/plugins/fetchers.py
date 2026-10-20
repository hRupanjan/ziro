"""Plugin source fetchers: turn a plugin source into a tree on disk (PR 5, K1).

A source is a frozen :class:`SourceSpec` (the kind plus the fields that kind
needs). :func:`fetch` materializes it into a directory that must not exist yet
and returns a version hint (the commit sha for the git kinds, the sha256 hex
for an archive, "" otherwise).

The git kinds run ``git`` from an argv list (never a shell), in a
non-interactive environment (D59: ``GIT_TERMINAL_PROMPT=0``,
``GCM_INTERACTIVE=never``, an ssh ``BatchMode``), with a timeout and captured
output. Every ref, sha and url is validated before it reaches the command line,
so a source can never become an option, a transport helper (``ext::``) or a
config injection. A failing fetch leaves no tree behind and never carries a
credential in its message.

Import-light (stdlib only): no graph, no torch, no langchain.
"""

from __future__ import annotations

import functools
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Literal, Mapping, Sequence, cast

from ziro.plugins.text import printable_ascii
from ziro.sources.base import UnsafePathError, check_rel_path

SpecKind = Literal["local", "git", "git-subdir", "archive", "npm", "command"]
ApproveFn = Callable[[str], bool]

KINDS: frozenset[str] = frozenset({"local", "git", "git-subdir", "archive", "npm", "command"})

GIT_TIMEOUT_S = 300.0
SSH_PROBE_TIMEOUT_S = 10.0
SSH_PROBE_CONNECT_TIMEOUT_S = 5
MAX_DISPLAY_CHARS = 500
MAX_MESSAGE_CHARS = 300


class FetchError(Exception):
    """A fetch failed. The message is safe to show: it never carries a secret."""


@dataclass(frozen=True)
class SourceSpec:
    """One plugin source, in the shape the marketplace entries use."""

    kind: SpecKind
    url: str = ""
    path: str = ""
    ref: str | None = None
    sha: str | None = None
    sha256: str | None = None
    package: str = ""
    version: str | None = None
    registry: str | None = None
    command: str | tuple[str, ...] = ""
    headers: tuple[tuple[str, str], ...] = ()
    headers_helper: str = ""

    def display(self) -> str:
        """The source as one line of text (the exact text an approval shows)."""
        if self.kind == "git":
            return self.url
        if self.kind == "git-subdir":
            return f"{self.url}#{self.path}"
        if self.kind == "archive":
            return self.url
        if self.kind == "npm":
            return f"{self.package}@{self.version}" if self.version else self.package
        if self.kind == "command":
            return _command_text(self)
        return self.path

    def safe_display(self) -> str:
        """``display()`` for a console: ASCII only, no control characters."""
        return printable_ascii(self.display())[:MAX_DISPLAY_CHARS]

    def to_json(self) -> dict[str, object]:
        """The ledger shape (a plain dict, so it survives ``json.dumps``)."""
        command: object = list(self.command) if isinstance(self.command, tuple) else self.command
        return {
            "kind": self.kind,
            "url": self.url,
            "path": self.path,
            "ref": self.ref,
            "sha": self.sha,
            "sha256": self.sha256,
            "package": self.package,
            "version": self.version,
            "registry": self.registry,
            "command": command,
            "headers": [list(h) for h in self.headers],
            "headers_helper": self.headers_helper,
        }

    @classmethod
    def from_json(cls, d: Mapping[str, object]) -> SourceSpec:
        """Read back :meth:`to_json`. Raises ``ValueError`` on an unknown kind.

        The ledger reader catches it: a hand-edited ledger must never crash a
        session.
        """
        kind = d.get("kind")
        if not isinstance(kind, str) or kind not in KINDS:
            raise ValueError(f"unknown source kind: {kind!r}")
        command = d.get("command", "")
        if isinstance(command, (list, tuple)):
            command = tuple(str(c) for c in command)
        elif not isinstance(command, str):
            command = ""
        headers: list[tuple[str, str]] = []
        raw_headers = d.get("headers", ())
        if isinstance(raw_headers, (list, tuple)):
            for item in raw_headers:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    headers.append((str(item[0]), str(item[1])))
        return cls(
            kind=cast(SpecKind, kind),
            url=_text(d.get("url")),
            path=_text(d.get("path")),
            ref=_optional_text(d.get("ref")),
            sha=_optional_text(d.get("sha")),
            sha256=_optional_text(d.get("sha256")),
            package=_text(d.get("package")),
            version=_optional_text(d.get("version")),
            registry=_optional_text(d.get("registry")),
            command=command,
            headers=tuple(headers),
            headers_helper=_text(d.get("headers_helper")),
        )


# --- small helpers -----------------------------------------------------------

def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _safe(text: str) -> str:
    """A message fragment: ASCII only, bounded, no control characters."""
    return printable_ascii(text)[:MAX_MESSAGE_CHARS]


def _command_text(spec: SourceSpec) -> str:
    """The command of a ``command`` source: the string, or the joined argv."""
    cmd = spec.command
    if isinstance(cmd, str):
        return cmd
    return shlex.join(cmd)


def approval_text(spec: SourceSpec) -> str | None:
    """The text a human must approve before the source runs (None when it runs
    nothing)."""
    if spec.kind == "command":
        return _command_text(spec)
    return None


# --- validation (every ref, sha and url is checked before it is used) --------

_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/+-]*$")
_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
# git's transport helper syntax: ``ext::sh -c ...`` runs a command, ``file::``
# and friends read a local path. Only a real transport is allowed.
_TRANSPORT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9+.-]*::")
_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")


def validate_ref(ref: str) -> str:
    """A git ref that can never be read as an option or a path escape."""
    r = ref.strip()
    if not _REF_RE.fullmatch(r) or ".." in r or "//" in r or r.endswith("/") or "/." in r:
        raise FetchError(f"invalid git ref: {_safe(ref)}")
    return r


def validate_sha(sha: str) -> str:
    """A commit id: hex only, so it can never be an option."""
    s = sha.strip().lower()
    if not _SHA_RE.fullmatch(s):
        raise FetchError("invalid commit sha")
    return s


def validate_git_url(url: str) -> str:
    """A git url that can never be an option, a transport helper or a config
    injection."""
    u = url.strip()
    if not u:
        raise FetchError("empty git url")
    if u.startswith("-"):
        raise FetchError("invalid git url")
    if _TRANSPORT_RE.match(u):
        raise FetchError("unsupported git transport")
    if "--upload-pack" in u:
        raise FetchError("invalid git url")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in u):
        raise FetchError("invalid git url")
    return u


def _as_file_url(url: str) -> str:
    """A local directory becomes a ``file://`` url.

    ``git clone --depth 1 /path`` ignores the depth (git says so and clones
    everything), so a shallow ref fetch would be a full clone. The ``file://``
    form keeps the depth. The path is percent-encoded, so a space in it is
    harmless.
    """
    try:
        p = Path(url)
        if p.is_dir():
            return p.resolve().as_uri()
    except (OSError, ValueError):
        pass
    return url


# --- git ---------------------------------------------------------------------

def git_env() -> dict[str, str]:
    """The environment every git process runs in (D59): no terminal prompt, no
    interactive credential manager, an ssh that never asks."""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    env["GIT_SSH_COMMAND"] = (os.environ.get("GIT_SSH_COMMAND") or "ssh") + " -o BatchMode=yes"
    return env


def run_git(
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    timeout: float = GIT_TIMEOUT_S,
) -> subprocess.CompletedProcess[str]:
    """Run ``git`` with the repo-local config neutered, captured, and bounded."""
    cmd = ["git", "-c", "core.fsmonitor=false", *args]
    return subprocess.run(
        cmd,
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=git_env(),
        timeout=timeout,
    )


def looks_git(source: str) -> bool:
    """Whether a raw source string names a git remote (a url or an ``owner/repo``)."""
    return source.startswith("git@") or source.endswith(".git") or "://" in source


# --- fetching ----------------------------------------------------------------

def rmtree(path: Path) -> None:
    """Delete a tree Ziro created. Never raises."""
    shutil.rmtree(path, ignore_errors=True)


def _fetch_local(spec: SourceSpec, dest: Path) -> str:
    src = Path(spec.path)
    if not src.is_dir():
        raise FetchError(f"local source not found: {_safe(spec.path)}")
    shutil.copytree(src, dest)
    return ""


def _fetch_git(spec: SourceSpec, dest: Path) -> str:
    raw = spec.url.strip()
    if not raw:
        raise FetchError("empty git url")
    url = validate_git_url(_as_file_url(raw))
    ref = validate_ref(spec.ref) if spec.ref else None
    sha = validate_sha(spec.sha) if spec.sha else None
    if sha:
        # A pinned sha needs the full history: a shallow clone cannot reach it.
        cmd = ["clone", "--no-checkout", "-q"]
        if ref:
            cmd += ["--branch", ref]
        cmd += ["--", url, str(dest)]
        run_git(cmd)
        run_git(["checkout", "-q", "--detach", sha, "--"], cwd=dest)
    else:
        cmd = ["clone", "-q", "--depth", "1"]
        if ref:
            cmd += ["--branch", ref]
        cmd += ["--", url, str(dest)]
        run_git(cmd)
    return run_git(["rev-parse", "HEAD"], cwd=dest).stdout.strip()


def _fetch_git_subdir(spec: SourceSpec, dest: Path) -> str:
    rel = spec.path.removeprefix("./").rstrip("/")
    try:
        rel = check_rel_path(rel)
    except UnsafePathError:
        raise FetchError(f"unsafe git-subdir path: {_safe(spec.path)}") from None
    with tempfile.TemporaryDirectory(prefix="ziro-subdir-") as tmp:
        clone = Path(tmp) / "repo"
        sha = _fetch_git(replace(spec, kind="git"), clone)
        root = clone.resolve()
        try:
            sub = (clone / rel).resolve()
        except (OSError, RuntimeError):
            raise FetchError(f"git-subdir path not found: {_safe(spec.path)}") from None
        # The subdir must be a real directory inside the checkout: a symlink out
        # of the tree resolves outside it and is refused.
        if not sub.is_dir() or not sub.is_relative_to(root):
            raise FetchError(f"git-subdir path not found: {_safe(spec.path)}")
        shutil.copytree(sub, dest, ignore=shutil.ignore_patterns(".git"))
    return sha


_CRED_RE = re.compile(r"(?P<pre>[A-Za-z][A-Za-z0-9+.-]*://)(?P<user>[^/\s:@]+):(?P<pw>[^/\s@]*)@")


def _redact(text: str) -> str:
    """Hide the password of a url: a git error must never print a token."""
    return _CRED_RE.sub(lambda m: f"{m.group('pre')}{m.group('user')}:***@", text)


def _describe(exc: BaseException) -> str:
    """A short, safe message for a failed fetch."""
    if isinstance(exc, subprocess.CalledProcessError):
        detail = exc.stderr.strip() if isinstance(exc.stderr, str) else ""
        first = detail.splitlines()[0] if detail else ""
        return _redact(first) or f"git failed with exit code {exc.returncode}"
    if isinstance(exc, subprocess.TimeoutExpired):
        limit = exc.timeout if isinstance(exc.timeout, (int, float)) else GIT_TIMEOUT_S
        return f"git timed out after {float(limit):g} s"
    return _redact(str(exc)) or exc.__class__.__name__


def _empty_dir(path: Path) -> bool:
    """Whether a path is an existing directory with no entry in it."""
    try:
        return next(path.iterdir(), None) is None
    except OSError:
        return False


def fetch(
    spec: SourceSpec,
    dest: Path,
    *,
    approve: ApproveFn | None = None,
    market_dir: Path | None = None,
) -> str:
    """Materialize ``spec`` into ``dest`` (which must not exist) and return the
    version hint. Raises :class:`FetchError` and nothing else.

    ``approve`` and ``market_dir`` belong to the command and archive kinds
    (ask-first and the headers helper); the git kinds ignore them.
    """
    if dest.is_symlink() or (dest.exists() and not _empty_dir(dest)):
        raise FetchError(f"destination already exists: {_safe(str(dest))}")
    if dest.exists():
        # git clones into an existing empty directory, the local copy does not:
        # removing it keeps both kinds the same.
        try:
            dest.rmdir()
        except OSError:
            raise FetchError(f"destination is not usable: {_safe(str(dest))}") from None
    hint = ""
    error: str | None = None
    try:
        if spec.kind == "local":
            hint = _fetch_local(spec, dest)
        elif spec.kind == "git":
            hint = _fetch_git(spec, dest)
        elif spec.kind == "git-subdir":
            hint = _fetch_git_subdir(spec, dest)
        else:
            raise FetchError(f"unsupported source kind: {spec.kind}")
    except FetchError as exc:
        error = str(exc)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, ValueError, RuntimeError) as exc:
        error = _describe(exc)
    if error is not None:
        rmtree(dest)
        # Raised outside the except block: the original error (whose argv may
        # hold a url with a token) never becomes this exception's context.
        raise FetchError(error) from None
    return hint


def fetch_raw(source: str, ref: str | None, dest: Path) -> None:
    """The installer's fetch: a git clone or a local copy into ``dest``."""
    if looks_git(source):
        fetch(SourceSpec("git", url=source, ref=ref), dest)
    else:
        fetch(SourceSpec("local", path=source), dest)


def compute_version(manifest_version: str, entry_version: str, spec: SourceSpec, hint: str) -> str:
    """The installed version (D60): the manifest, else the entry, else a hash."""
    if manifest_version:
        return manifest_version
    if entry_version:
        return entry_version
    if spec.kind in ("git", "archive") and hint:
        return hint[:12]
    if spec.kind == "git-subdir" and hint:
        path_hash = hashlib.sha256(spec.path.encode("utf-8")).hexdigest()[:8]
        return f"{hint[:12]}-{path_hash}"
    return "unknown"


# --- the SSH probe (D59) -----------------------------------------------------

def _prefer_https() -> bool:
    return (
        os.environ.get("ZIRO_PLUGIN_PREFER_HTTPS") == "1"
        or os.environ.get("CLAUDE_CODE_PLUGIN_PREFER_HTTPS") == "1"
    )


@functools.lru_cache(maxsize=1)
def ssh_github_ok() -> bool:
    """Whether ``ssh -T git@github.com`` authenticates (D59).

    GitHub exits 1 on success, so the answer is in the output, not the exit
    code. The probe never waits for a human: batch mode, a connect timeout and
    a hard timeout.
    """
    exe = shutil.which("ssh")
    if not exe:
        return False
    try:
        proc = subprocess.run(
            [
                exe,
                "-T",
                "-o",
                "BatchMode=yes",
                "-o",
                f"ConnectTimeout={SSH_PROBE_CONNECT_TIMEOUT_S}",
                "-o",
                "StrictHostKeyChecking=accept-new",
                "git@github.com",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=SSH_PROBE_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return "successfully authenticated" in (proc.stdout + proc.stderr)


def github_clone_url(repo: str) -> str:
    """The clone url of an ``owner/repo``: ssh when the probe passes, else https."""
    r = repo.strip().removesuffix(".git")
    if not _GITHUB_REPO_RE.fullmatch(r):
        raise FetchError(f"invalid github repository: {_safe(repo)}")
    if _prefer_https():
        return f"https://github.com/{r}.git"
    return f"git@github.com:{r}.git" if ssh_github_ok() else f"https://github.com/{r}.git"
