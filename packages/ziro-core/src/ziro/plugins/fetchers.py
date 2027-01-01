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

The archive kind downloads over https only (D60): every hop is vetted before
the request fires, the request is pinned to the vetted address (no DNS
rebinding), the body is bounded while it streams, and the archive is unpacked
with :func:`safe_extract`, which refuses every member that could escape the
staging directory and caps the entry count, the file size, the total size and
the compression ratio.

The ``npm`` kind packs the package with ``--ignore-scripts`` (a lifecycle
script is code, and no code runs before the user consented to the plugin) and
the ``command`` kind runs the entry's command. Both run a program, so both are
ask-first (D18): :func:`approval_text` returns the exact text a human must
approve, and :func:`fetch` refuses to run anything without an explicit yes for
that text, under ``ZIRO_STRICT_SECURITY``, or when the caller says that no
command may run (the auto-update path). A command runs from an argv list (never
a shell), in its own process group, with the allowlisted environment of the
hooks (no provider key), a bounded runtime that kills the whole group and a
capped output that is never logged, never in a message and never in the
context of an exception.

Import-light: no graph, no torch, no langchain. ``httpx`` is imported only
when a download actually runs.
"""

from __future__ import annotations

import functools
import gzip
import hashlib
import ipaddress
import json
import lzma
import os
import re
import shlex
import shutil
import socket
import stat
import struct
import subprocess
import tarfile
import tempfile
import threading
import time
import zipfile
import zlib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO, TYPE_CHECKING, Callable, Literal, Mapping, NamedTuple, Sequence, cast
from urllib.parse import urljoin, urlparse, urlunparse

from ziro.core import winjob
from ziro.core.cmdline import split_command
from ziro.core.proctree import CREATE_NEW_PROCESS_GROUP, kill_tree, spawning, track, untrack
from ziro.core.rmtree import rmtree as force_rmtree
from ziro.core.safepath import UnsafePathError, check_rel_path, is_link, which_on_path
from ziro.plugins.text import has_control, printable_ascii
from ziro.webfetch.ssrf import classify_address

# What a corrupt or truncated archive raises besides OSError: only FetchError leaves this module.
# ``gzip.BadGzipFile`` and the bz2 errors are OSError subclasses; ``lzma.LZMAError``,
# ``tarfile.TarError``, ``zipfile.BadZipFile`` and ``zlib.error`` are not.
_ARCHIVE_ERRORS = (
    OSError, RuntimeError, ValueError, EOFError, NotImplementedError, struct.error, zlib.error,
    zipfile.BadZipFile, zipfile.LargeZipFile, tarfile.TarError, lzma.LZMAError, gzip.BadGzipFile,
)

if TYPE_CHECKING:  # pragma: no cover - the import is only for the types
    import httpx

SpecKind = Literal["local", "git", "git-subdir", "archive", "npm", "command"]
ApproveFn = Callable[[str], bool]

KINDS: frozenset[str] = frozenset({"local", "git", "git-subdir", "archive", "npm", "command"})

GIT_TIMEOUT_S = 300.0
SSH_PROBE_TIMEOUT_S = 10.0
SSH_PROBE_CONNECT_TIMEOUT_S = 5
MAX_DISPLAY_CHARS = 500
MAX_MESSAGE_CHARS = 300

# Download caps (D60).
ARCHIVE_MAX_BYTES = 256 * 1024 * 1024
ARCHIVE_TIMEOUT_S = 120.0
MARKET_JSON_MAX_BYTES = 5 * 1024 * 1024
MARKET_JSON_TIMEOUT_S = 10.0
MAX_REDIRECTS = 5

# The npm and the command kinds run a program (D18, D60).
NPM_TIMEOUT_S = 300.0
COMMAND_TIMEOUT_S = 600.0
HEADERS_HELPER_TIMEOUT_S = 10.0
# The bytes kept per stream: a chattier command is drained and the rest dropped.
MAX_PROCESS_OUTPUT_BYTES = 256 * 1024
# The longest command text a human can be asked to approve. A longer one is
# refused: the user has to see the whole command to say yes to it.
MAX_COMMAND_CHARS = 2000

# The one message a refused command gets (the CLI and the TUI show it as it is).
COMMAND_REFUSED = (
    "commands from plugin sources need an interactive yes and are refused in "
    "non-interactive runs and under ZIRO_STRICT_SECURITY"
)
# The message for a context where no command may run at all (the auto-update and
# the dependency installs, D60). It is a different message on purpose: a
# refusal a human can still say yes to is not the same as a context that forbids
# the command, and the installer maps the two differently.
COMMAND_NOT_ALLOWED = "commands from plugin sources are refused in this context"

# Extraction caps (D60).
MAX_ENTRIES = 100_000
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_TOTAL_BYTES = 1024 * 1024 * 1024
# The zip central directory is parsed whole: ~46 bytes of header plus the name per entry.
MAX_ZIP_DIRECTORY_BYTES = 16 * 1024 * 1024
MAX_RATIO = 50
CHUNK_BYTES = 1024 * 1024

# Host names that name a metadata service: never a download target.
REFUSED_HOSTNAMES = frozenset({"metadata.google.internal", "metadata"})
_REDIRECT_STATUS = frozenset({301, 302, 303, 307, 308})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

# The transport the downloader uses (``None`` = the default one). A test hook.
_HTTP_TRANSPORT: httpx.BaseTransport | None = None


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


def _argv_text(cmd: str | Sequence[str]) -> str:
    """The argv a command runs, as a list with every control character escaped.

    A string is tokenized the way :func:`_command_argv` does it, so the approved
    text is the argv that runs and not the string it came from.
    """
    argv: list[str] | None = None
    if isinstance(cmd, str):
        try:
            argv = split_command(cmd)
        except ValueError:
            argv = None
    else:
        argv = [str(part) for part in cmd]
    return ascii(argv if argv is not None else cmd)


def approval_text(spec: SourceSpec) -> str | None:
    """The text a human must approve before the source runs (None when it runs
    nothing).

    A ``command`` source runs a command: its text is the exact argv, as a list.
    An archive with a ``headersHelper`` runs that helper before the download
    and sends its output as headers to the entry's host: the text says so and
    shows the helper's argv. Both are ask-first (D18).
    """
    if spec.kind == "command":
        return _argv_text(spec.command)
    if spec.kind == "archive" and spec.headers_helper:
        host = _safe(_origin(spec.url)[1]) or "(no host)"
        return (
            "headers helper, runs before the download and sends its output as "
            f"headers to {host}: {_argv_text(spec.headers_helper)}"
        )
    return None


def approval_display(spec: SourceSpec) -> str:
    """The approval text as a console can show it (ASCII only, no control characters).

    A marketplace entry writes this text, so it could carry escape sequences
    that repaint or forge the approval prompt. The text that runs is the exact
    text of :func:`approval_text`; this is only its rendering.
    """
    text = approval_text(spec)
    if text is None:
        return ""
    return printable_ascii(text)


def _strict_security() -> bool:
    """Whether ``ZIRO_STRICT_SECURITY`` forbids third-party code (fail-closed)."""
    from ziro.core.trust import strict_security

    return strict_security()


def _process_env() -> dict[str, str]:
    """The environment a plugin-run process inherits (the hooks allowlist, PR 3).

    Only the OS basics, the locale and the proxy/CA variables: a provider key,
    a token and every ``ZIRO_*`` setting stay out.
    """
    from ziro.hooks.cc import allowed_env

    return allowed_env()


def _drain(stream: IO[bytes], sink: bytearray) -> None:
    """Read a stream into a capped sink (the rest is dropped, never kept)."""
    try:
        while chunk := stream.read(65536):
            if len(sink) < MAX_PROCESS_OUTPUT_BYTES:
                sink += chunk[: MAX_PROCESS_OUTPUT_BYTES - len(sink)]
    except (OSError, ValueError):
        pass


def _run_bounded(
    argv: list[str], *, cwd: Path | None, timeout: float, env: Mapping[str, str] | None = None
) -> tuple[int, bytes, bool]:
    """Run ``argv`` (never a shell) and return ``(exit code, stdout, timed out)``.

    The process runs in its own group, so a timeout kills the whole tree. The
    stdin is closed, the stderr is dropped and the stdout is capped: what a
    plugin prints is never kept beyond the cap, never logged and never put in a
    message. The command text itself is the approved text, not a secret.
    """
    proc: subprocess.Popen[bytes] | None = None
    with spawning():
        try:
            proc = subprocess.Popen(
                argv,
                cwd=str(cwd) if cwd is not None else None,
                env=dict(env) if env is not None else _process_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=os.name != "nt",
                # own group: killable. Windows: suspended, put in a job object, resumed, so that a child which outlives
                # the command (and has no parent for taskkill /T to find) is still ended with it
                creationflags=0x00000200 | winjob.CREATE_SUSPENDED if os.name == "nt" else 0,
            )
        except OSError:
            proc = None
        if proc is not None:
            winjob.adopt(proc.pid, resume=True, handle=winjob.process_handle(proc))  # no-op off Windows
            track(proc)  # the session's teardown (a hangup, a quit) ends it with the rest of the children
    if proc is None:
        # Raised outside the except block: the original error never becomes
        # this exception's context.
        raise FetchError("the command could not be started")
    out = bytearray()
    stdout = proc.stdout
    assert stdout is not None
    reader = threading.Thread(target=_drain, args=(stdout, out), daemon=True)
    reader.start()
    timed_out = False
    code = 0
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_tree(proc)
        try:
            code = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            code = -1
    finally:
        # Also after a normal exit (and an interrupt): no child outlives the run.
        kill_tree(proc)
        winjob.terminate(proc.pid)
        untrack(proc)
        reader.join(timeout=5)
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
    return code, bytes(out), timed_out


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
    refusal = credential_refusal(u)
    if refusal:
        raise FetchError(refusal)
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

_GIT_DROPPED_ENV = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)

# The git variables that carry CONFIG SCOPE in the COMMAND LINE: they outrank
# the global file, so a ``GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=filter.x.smudge``
# in the environment would re-introduce exactly the config the isolation
# removes (a fetched repo selects that filter through its .gitattributes).
_GIT_SCOPED_CONFIG_ENV = ("GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS")

# The git version that understands ``GIT_CONFIG_GLOBAL`` and
# ``GIT_CONFIG_NOSYSTEM`` (2.32, 2021). An older git ignores both, so the
# user's global config would be read again.
_GIT_CONFIG_ENV_MIN = (2, 32)

# The extra git configuration Ziro adds to every git process. It is a Ziro-owned
# value, NEVER read from the environment: an environment variable that carries
# git config would re-introduce exactly the config the isolation removes. The
# offline tests use it to redirect a remote to a local repository.
GIT_CONFIG_EXTRA: tuple[str, ...] = ()

# git speaks no protocol but these, whatever a url or a submodule says (``file``, ``git``, ``http``,
# ``ext`` and every transport helper stay off). Passed as ``-c`` options before ``GIT_CONFIG_EXTRA``.
GIT_PROTOCOL_CONFIG: tuple[str, ...] = (
    "protocol.allow=never", "protocol.https.allow=always", "protocol.ssh.allow=always")


def _is_scoped_config_env(key: str) -> bool:
    """Whether an environment variable carries command-line scope git config."""
    return (
        key in _GIT_SCOPED_CONFIG_ENV
        or key.startswith("GIT_CONFIG_KEY_")
        or key.startswith("GIT_CONFIG_VALUE_")
    )


@functools.lru_cache(maxsize=1)
def git_version() -> tuple[int, int] | None:
    """The (major, minor) version of the git on PATH (None when unknown).

    Read once per process: the answer cannot change under us, and every fetch
    would otherwise pay for a ``git version`` call."""
    try:
        proc = subprocess.run(
            ["git", "version"], stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"(\d+)\.(\d+)", proc.stdout or "")
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def _git_config_env_supported() -> bool:
    """Whether this git understands ``GIT_CONFIG_GLOBAL``/``GIT_CONFIG_NOSYSTEM``."""
    version = git_version()
    return version is None or version >= _GIT_CONFIG_ENV_MIN


def _git_read_env() -> dict[str, str]:
    """The environment the ``git config`` reads run in.

    The command-line scope variables are dropped: they would add a credential
    helper (or anything else) the user's own config does not have."""
    return {k: v for k, v in os.environ.items() if not _is_scoped_config_env(k)}


@functools.lru_cache(maxsize=1)
def _git_config_file() -> str:
    """A git config that holds ONLY the user's ``credential.*`` entries.

    A fetched repository selects filters through ``.gitattributes``, and the
    user's own config defines what a filter runs (``filter.<x>.smudge``), so the
    user's global and system config stay out of every git process. A private
    repository still needs its credential helper, so the credential section is
    the one thing carried over. ``""`` when the file cannot be made (no helper).
    """
    import atexit

    try:
        listed = subprocess.run(
            ["git", "config", "-z", "--get-regexp", r"^credential\."],
            cwd=tempfile.gettempdir(), stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=10,
            env=_git_read_env(),
        ).stdout
        folder = tempfile.mkdtemp(prefix="ziro-gitcfg-")
    except (OSError, subprocess.SubprocessError):
        return ""
    atexit.register(force_rmtree, folder, ignore_errors=True)
    path = Path(folder) / "gitconfig"
    # Written from here, never through ``git config --file``: a helper line can hold an inline token, and an
    # argv entry is readable by every user in /proc/<pid>/cmdline.
    lines: list[str] = []
    for record in filter(None, listed.split("\0")):
        key, _, value = record.partition("\n")
        entry = _git_config_entry(key, value)
        if entry:
            lines.append(entry)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("".join(lines))
    return str(path)


def _git_config_entry(key: str, value: str) -> str:
    """One ``credential.*`` setting as git-config text ("" for a key that cannot be written safely).

    The value is quoted (``\\``, ``"``, newline and tab escaped), so it cannot end its line and start another."""
    section, _, rest = key.partition(".")
    subsection, _, name = rest.rpartition(".")
    if section.lower() != "credential" or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*", name):
        return ""
    if "\n" in subsection or "\0" in subsection:
        return ""

    def quote(text: str) -> str:
        return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")

    head = f'[credential "{quote(subsection)}"]' if subsection else "[credential]"
    return f'{head}\n\t{name} = "{quote(value)}"\n'



@functools.lru_cache(maxsize=1)
def _legacy_git_home() -> tuple[str, str]:
    """(HOME, XDG_CONFIG_HOME) for a git older than 2.32.

    Such a git ignores ``GIT_CONFIG_GLOBAL``, so the user's global config (where
    a filter smudge lives) would be read again. The scratch home hides it:
    ``HOME`` points at an empty folder and the credential section Ziro carries
    over is written as the XDG config, so a private repository still
    authenticates.

    SSH keys and known_hosts keep working: OpenSSH expands ``~`` through the
    passwd entry, not through ``$HOME``, and the user's ``.ssh`` and
    ``.git-credentials`` are linked into the scratch home for the tools that do
    read ``$HOME``."""
    import atexit

    folder = Path(tempfile.mkdtemp(prefix="ziro-git-home-"))
    atexit.register(force_rmtree, folder, ignore_errors=True)
    home = folder / "home"
    xdg = home / ".config"
    (xdg / "git").mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(folder, 0o700)
    except OSError:
        pass
    config = _git_config_file()
    if config:
        try:
            shutil.copyfile(config, xdg / "git" / "config")
        except OSError:
            pass
    # The user's ssh keys and a stored credential stay reachable for the tools
    # that read them from $HOME (a symlink, never a copy of a secret).
    real_home = Path.home()
    for name in (".ssh", ".git-credentials"):
        source = real_home / name
        if not source.exists():
            continue
        try:
            (home / name).symlink_to(source)
        except OSError:
            pass
    return str(home), str(xdg)


def git_env() -> dict[str, str]:
    """The environment every git process runs in (D59): no terminal prompt, no
    interactive credential manager, an ssh that never asks, and no user or
    system git config beyond the credential helpers (a fetched repository must
    never reach a filter or any other command that config defines).

    ``HOME`` stays for ssh (and for the credential helpers) unless this git is
    too old for ``GIT_CONFIG_GLOBAL``: such a git is given a scratch ``HOME``
    and ``XDG_CONFIG_HOME`` instead, so the user's global config stays out of
    it. ``ZIRO_PLUGIN_PREFER_HTTPS`` only picks the clone url and does not touch
    git."""
    env = {k: v for k, v in os.environ.items() if k not in _GIT_DROPPED_ENV}
    # The command-line scope config is dropped: it outranks the global file the
    # isolation points at, so it would bring the filtered config back.
    for key in [k for k in env if _is_scoped_config_env(k)]:
        del env[key]
    # An empty askpass program outranks core.askPass and SSH_ASKPASS, and git
    # then falls back to the terminal, which GIT_TERMINAL_PROMPT=0 disables.
    env["GIT_ASKPASS"] = ""
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    env["GIT_SSH_COMMAND"] = (os.environ.get("GIT_SSH_COMMAND") or "ssh") + " -o BatchMode=yes"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    if _git_config_env_supported():
        env["GIT_CONFIG_GLOBAL"] = _git_config_file() or os.devnull
    else:
        home, xdg = _legacy_git_home()
        env["HOME"] = home
        env["XDG_CONFIG_HOME"] = xdg
    return env


def run_git(
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    timeout: float = GIT_TIMEOUT_S,
) -> subprocess.CompletedProcess[str]:
    """Run ``git`` with the repo-local config neutered, captured, and bounded.

    git runs in its own process group: a timeout kills the whole tree (``ssh``,
    ``git-remote-https``, a credential helper), not just ``git`` itself.
    """
    cmd = ["git", "-c", "core.fsmonitor=false"]
    for entry in (*GIT_PROTOCOL_CONFIG, *GIT_CONFIG_EXTRA):
        cmd += ["-c", entry]
    cmd += list(args)
    with spawning():
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=git_env(),
            start_new_session=os.name != "nt",
            creationflags=CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )
        track(proc)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except BaseException:
        kill_tree(proc)
        try:
            proc.communicate(timeout=5)  # reap it, so the pid is really gone
        except subprocess.TimeoutExpired:
            pass
        raise
    finally:
        untrack(proc)
    if proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, cmd, stdout, stderr)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def looks_git(source: str) -> bool:
    """Whether a raw source string names a git remote (a url or an ``owner/repo``)."""
    return source.startswith("git@") or source.endswith(".git") or "://" in source


# --- fetching ----------------------------------------------------------------

def rmtree(path: Path) -> None:
    """Delete a tree Ziro created. Never raises. Read-only files (a git clone's packs on Windows) go too."""
    force_rmtree(path, ignore_errors=True)


def refuse_escaping_links(dest: Path, what: str) -> None:
    """Refuse a tree that holds a link resolving outside it (the tree is removed).

    Links are copied as links (never followed): one that points out of the
    copied tree would smuggle outside data in as plugin content.
    """
    root = dest.resolve()
    for path in dest.rglob("*"):
        if is_link(path):  # a junction too: Path.resolve() follows it, is_symlink() does not see it
            try:
                inside = path.resolve().is_relative_to(root)
            except (OSError, RuntimeError):
                inside = False
            if not inside:
                rmtree(dest)
                raise FetchError(f"{what} holds a link out of the tree: {_safe(path.relative_to(dest).as_posix())}")


def _fetch_local(spec: SourceSpec, dest: Path, notes: list[str] | None = None) -> str:
    src = Path(spec.path)
    if not src.is_dir():
        raise FetchError(f"local source not found: {_safe(spec.path)}")
    # copytree walks INTO a Windows junction (it is not a symlink to it): the target's files would arrive as
    # ordinary plugin content, so a junction is left out, and said so in ``notes``
    def junctions(folder: str, names: list[str]) -> set[str]:
        skipped = {n for n in names if is_link(os.path.join(folder, n)) and not os.path.islink(os.path.join(folder, n))}
        if notes is not None:
            for name in sorted(skipped):
                rel = Path(os.path.relpath(os.path.join(folder, name), src)).as_posix()
                notes.append(f"skipped a junction in the plugin folder: {_safe(rel)}")
        return skipped

    shutil.copytree(src, dest, symlinks=True, ignore=junctions)
    refuse_escaping_links(dest, "local source")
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
        shutil.copytree(sub, dest, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        refuse_escaping_links(dest, "git-subdir source")
    return sha


# --- credentials --------------------------------------------------------------

# A url that carries a secret in its userinfo (``https://user:pw@host``). The
# userinfo of an ssh url is a bare user (``ssh://git@host``) and carries no
# secret, so the scheme is checked before the match counts.
_CRED_USERINFO_RE = re.compile(r"(?P<pre>[A-Za-z][A-Za-z0-9+.-]*://)(?P<userinfo>[^/\s@]*)@")

# The names that say the value next to them is a credential: a query parameter
# (``?token=``), an option (``--api-key=``) or a header.
_CRED_NAMES = (
    "access[_-]?token", "auth[_-]?token", "api[_-]?key", "apikey", "key",
    "password", "passwd", "secret", "signature", "sig", "credential",
    "credentials", "auth", "bearer", "session[_-]?token", "refresh[_-]?token",
    "private[_-]?token", "token",
)

# A credential-named assignment anywhere in the text: ``?token=``, ``--api-key=``
# or ``token=``. The name must start a word, so ``monkey=`` is not a match.
# ``X-Amz-Signature=`` and ``X-Goog-Credential=`` (a presigned url) are credentials too.
_CRED_PARAM_RE = re.compile(
    r"(?i)(?P<pre>^|[\s\"'`?&;,(\[])(?P<name>(?:x-(?:amz|goog)-)?(?:" + "|".join(_CRED_NAMES) + r")=)(?P<value>[^\s&]*)"
)

# A token-shaped value: a GitHub, GitLab or Slack personal access token.
_CRED_TOKEN_RE = re.compile(
    r"(?i)\b(?:gh[pousr]_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}"
    r"|glpat-[A-Za-z0-9_-]{8,}|glptt-[A-Za-z0-9_-]{8,}|xox[baprs]-[A-Za-z0-9-]{8,})\b"
)

# An authorization value: a bearer or a basic credential. The value must look
# like a real token (eight characters or more), so a placeholder never trips it.
_CRED_AUTH_RE = re.compile(r"(?i)\b(?:bearer|basic)\s+(?P<value>[A-Za-z0-9._~+/=-]{8,})")

# The header names that carry a credential whatever the value looks like.
_CRED_HEADER_NAMES: frozenset[str] = frozenset({
    "authorization", "proxy-authorization", "x-api-key", "api-key",
    "x-auth-token", "x-access-token", "private-token", "x-amz-security-token",
})

# A credential value must be at least this long to count: a placeholder
# ("Bearer x") is not a secret.
_CRED_MIN_VALUE = 8

# The scheme a credential value may carry ("Bearer <token>").
_CRED_SCHEME_RE = re.compile(r"(?i)^\s*(?:bearer|basic|token)\s+")

# The refusals (each one names a credential, never the value).
_CRED_REFUSAL_URL = "the url carries a credential; use a git credential helper or an ssh key instead"
_CRED_REFUSAL_PARAM = (
    "the source carries a credential; use a git credential helper or an ssh key instead"
)
_CRED_REFUSAL_TOKEN = (
    "the source carries a credential; use a git credential helper or an ssh key instead"
)
_CRED_REFUSAL_AUTH = (
    "the source carries a credential; use a git credential helper or an ssh key instead"
)


def _carries_a_value(value: object) -> bool:
    """Whether a value is a real credential (long enough to be one).

    The scheme is not part of the secret: "Bearer x" is a placeholder, while
    "Bearer <a real token>" is a credential.
    """
    if isinstance(value, str):
        secret = _CRED_SCHEME_RE.sub("", value).strip()
        return len(secret) >= _CRED_MIN_VALUE
    if isinstance(value, (list, tuple)):
        return any(_carries_a_value(item) for item in value)
    return value is not None


def _header_refusal(name: object, value: object) -> str:
    """The refusal for a header whose NAME says it carries a credential."""
    if not isinstance(name, str):
        return ""
    if name.strip().lower() not in _CRED_HEADER_NAMES:
        return ""
    if not _carries_a_value(value):
        return ""
    return _CRED_REFUSAL_AUTH


def credential_refusal(text: str) -> str:
    """A refusal message when the text carries a credential ("" when it is clean).

    A secret in a source would be written to the registry, the ledger and the
    logs, so such a source is refused: a git credential helper or an ssh key
    is the way to reach a private repository. A bare ssh user
    (``ssh://git@host``) is not a credential.

    The WHOLE text is scanned, not only its start: a credential hides in the
    middle of a command, in a header value, in a query parameter or behind a
    path segment, so a source that carries one anywhere is refused.
    """
    for m in _CRED_USERINFO_RE.finditer(text):
        userinfo = m.group("userinfo")
        scheme = m.group("pre").lower().split(":")[0]
        if ":" not in userinfo and scheme in ("ssh", "git+ssh", "git"):
            continue  # a bare ssh user is a key, not a secret
        return _CRED_REFUSAL_URL
    if _CRED_PARAM_RE.search(text):
        return _CRED_REFUSAL_PARAM
    if _CRED_TOKEN_RE.search(text):
        return _CRED_REFUSAL_TOKEN
    if _CRED_AUTH_RE.search(text):
        return _CRED_REFUSAL_AUTH
    return ""


def source_credential_refusal(source: object) -> str:
    """A refusal message when any string inside a source carries a credential.

    A source is a nested structure (a spec dict, a header map, a command argv),
    so every string in it is checked: a token in a header value or in a command
    argument is as much of a secret as one in the url. A header whose NAME says
    it carries a credential is refused whatever its value looks like.
    """
    if isinstance(source, str):
        return credential_refusal(source)
    if isinstance(source, Mapping):
        for name, value in source.items():
            refusal = _header_refusal(name, value)
            if refusal:
                return refusal
            refusal = source_credential_refusal(name)
            if refusal:
                return refusal
            refusal = source_credential_refusal(value)
            if refusal:
                return refusal
        return ""
    if isinstance(source, (list, tuple)):
        if len(source) == 2 and all(isinstance(item, str) for item in source):
            # a header pair: ("Authorization", "Bearer ...")
            refusal = _header_refusal(source[0], source[1])
            if refusal:
                return refusal
        for value in source:
            refusal = source_credential_refusal(value)
            if refusal:
                return refusal
    return ""


def redact(text: str) -> str:
    """Hide every credential a text carries: the userinfo of a url, the value of
    a credential-named assignment, a token-shaped value and an authorization
    value."""
    out = _CRED_USERINFO_RE.sub(lambda m: f"{m.group('pre')}***@", text)
    out = _CRED_PARAM_RE.sub(lambda m: f"{m.group('pre')}{m.group('name')}***", out)  # the separator stays
    out = _CRED_TOKEN_RE.sub("***", out)
    out = _CRED_AUTH_RE.sub(lambda m: re.sub(r"\s+\S+", " ***", m.group(0)), out)
    return out


def _describe(exc: BaseException) -> str:
    """A short, safe message for a failed fetch."""
    if isinstance(exc, subprocess.CalledProcessError):
        detail = exc.stderr.strip() if isinstance(exc.stderr, str) else ""
        first = detail.splitlines()[0] if detail else ""
        return _safe(redact(first)) or f"git failed with exit code {exc.returncode}"
    if isinstance(exc, subprocess.TimeoutExpired):
        limit = exc.timeout if isinstance(exc.timeout, (int, float)) else GIT_TIMEOUT_S
        return f"git timed out after {float(limit):g} s"
    return _safe(redact(str(exc))) or exc.__class__.__name__


def _empty_dir(path: Path) -> bool:
    """Whether a path is an existing directory with no entry in it."""
    try:
        return next(path.iterdir(), None) is None
    except OSError:
        return False


def _fetch_archive(spec: SourceSpec, dest: Path, *, market_dir: Path | None = None) -> str:
    """Download an archive and unpack it into ``dest`` (D60).

    The sha256 pin is honored before anything is unpacked. The archive is
    unpacked into a fresh staging directory and only moved into ``dest`` when
    it is complete, so a failed extraction never leaves a half tree behind.
    The entry's headers (and the headers helper, when it has one) are sent to
    the entry's own host only.
    """
    url = spec.url.strip()
    if not url:
        raise FetchError("empty archive url")
    headers = dict(spec.headers)
    if spec.headers_helper:
        headers.update(_run_headers_helper(spec.headers_helper, market_dir))
    data = download(
        url,
        headers=headers,
        max_bytes=ARCHIVE_MAX_BYTES,
        timeout=ARCHIVE_TIMEOUT_S,
    )
    digest = hashlib.sha256(data).hexdigest()
    pin = spec.sha256.strip().lower() if spec.sha256 else ""
    if pin:
        if not _SHA256_RE.fullmatch(pin):
            raise FetchError("invalid sha256 pin")
        if pin != digest:
            raise FetchError("archive sha256 mismatch")
    with tempfile.TemporaryDirectory(prefix="ziro-archive-") as tmp:
        root = Path(tmp)
        blob = root / "archive.bin"
        blob.write_bytes(data)
        staging = root / "tree"
        staging.mkdir()
        safe_extract(blob, staging, strip_top=True)
        shutil.move(str(staging), str(dest))
    return digest


# --- the npm source ------------------------------------------------------------

# A package name: an optional scope, then the name. Never a dash (an option),
# never a colon (a ``file:``, ``git+`` or url spec).
_NPM_NAME_RE = re.compile(r"^(?:@[A-Za-z0-9][A-Za-z0-9._-]*/)?[A-Za-z0-9][A-Za-z0-9._-]*$")
# A version or a range: no space (it would smuggle a second argument), no colon.
_NPM_VERSION_RE = re.compile(r"^[A-Za-z0-9~^*<>=|][A-Za-z0-9~^*<>=|.\-+]*$")
# npm-package-arg reads a spec that ends in one of these as a local FILE spec.
_NPM_FILE_SUFFIXES = (".tgz", ".tar", ".tar.gz")
NPM_DEFAULT_REGISTRY = "https://registry.npmjs.org/"


def _npm_package(spec: SourceSpec) -> str:
    """The package spec ``npm pack`` gets: a package name and an optional version."""
    package = spec.package.strip()
    if not package or not _NPM_NAME_RE.fullmatch(package) or package.lower().endswith(_NPM_FILE_SUFFIXES):
        raise FetchError(f"invalid npm package: {_safe(package)}")
    version = (spec.version or "").strip()
    if version and (not _NPM_VERSION_RE.fullmatch(version) or version.lower().endswith(_NPM_FILE_SUFFIXES)):
        raise FetchError(f"invalid npm version: {_safe(version)}")
    return f"{package}@{version}" if version else package


def _npm_registry(spec: SourceSpec) -> str:
    """The registry to pack from: https only, and not a local or internal host.

    The host name is checked, not resolved (npm resolves it itself), so this is
    best effort: an address literal or a name of a local or metadata host is refused.
    """
    registry = (spec.registry or "").strip()
    if not registry:
        return NPM_DEFAULT_REGISTRY
    try:
        parsed = urlparse(registry)
        host = parsed.hostname
    except ValueError:
        raise FetchError("invalid npm registry") from None
    if parsed.scheme.lower() != "https" or not host:
        raise FetchError("npm registry must be an https url")
    name = host.lower().rstrip(".")
    if name in REFUSED_HOSTNAMES or name == "localhost" or name.endswith(".localhost") or classify_address(name):
        raise FetchError("npm registry host is not allowed")
    return registry


def npm_isolated_env(root: Path, *, config_dir: Path | None = None) -> dict[str, str]:
    """The environment of an npm/bun child: the allowlist and an EMPTY user
    and global npm config.

    The isolation the npm fetch uses, shared with the Node dependency install
    (D93): the user's own ``.npmrc`` (and a hostile one in the process cwd)
    never applies, so it can never redirect the registry. The two config files
    are written into ``root`` (or into ``config_dir`` when the caller keeps its
    own folder free of them)."""
    folder = config_dir or root
    userrc, globalrc = folder / "userrc", folder / "globalrc"
    userrc.write_text("", encoding="utf-8")
    globalrc.write_text("", encoding="utf-8")
    env = _process_env()
    env["npm_config_userconfig"] = str(userrc)
    env["npm_config_globalconfig"] = str(globalrc)
    return env


def _newest_tarball(directory: Path) -> Path | None:
    """The newest ``*.tgz`` of a directory (``npm pack`` writes exactly one)."""
    try:
        packs = sorted(
            (p for p in directory.glob("*.tgz") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
        )
    except OSError:
        return None
    return packs[-1] if packs else None


_CMD_META = re.compile(r'[\^&|<>%"!\r\n]')  # characters cmd.exe reads as syntax inside a .cmd/.bat command line


def _npm_argv(exe: str, args: list[str], *, windows: bool = os.name == "nt") -> list[str]:
    """The argv that runs npm with ``args``.

    On Windows ``npm`` is ``npm.cmd``, and CreateProcess runs a .cmd through ``cmd.exe``, which reads ``^``
    (the caret of a ``^1.2.0`` version range), ``&``, ``|``, ``<``, ``>`` and ``%`` as syntax: the range was
    installed as an exact version, a ``>=`` range wrote a file named ``=1.2.0``, and a registry url with ``&``
    ran a second command. The shim only starts ``node npm-cli.js``, so run that directly and no shell reads the
    arguments. Without that script, an argument cmd.exe would reinterpret is refused rather than mangled."""
    if not windows or not exe.lower().endswith((".cmd", ".bat")):
        return [exe, *args]
    base = os.path.dirname(exe)
    cli = os.path.join(base, "node_modules", "npm", "bin", "npm-cli.js")
    # the node beside the shim, as the shim itself runs it (and so the npm-cli.js bundled with that node, on
    # purpose): never a PATH or cwd search, the cwd is the user's checkout
    node = os.path.join(base, "node.exe")
    if os.path.isabs(base) and os.path.isfile(node) and os.path.isfile(cli):
        return [node, cli, *args]
    if any(_CMD_META.search(a) for a in args):
        raise FetchError("npm is a .cmd script here and cmd.exe would reinterpret the package specification")
    return [exe, *args]


def _fetch_npm(spec: SourceSpec, dest: Path) -> str:
    """``npm pack`` the package and unpack the tarball into ``dest`` (D60).

    The pack runs with ``--ignore-scripts``: a lifecycle script is code, and
    no code of the package runs before the user consented to the plugin. The
    pack destination is a fresh directory and the tarball is unpacked into a
    fresh staging tree, so a failed pack leaves nothing behind.
    """
    exe = which_on_path("npm")
    if not exe:
        raise FetchError("npm not found on PATH")
    package = _npm_package(spec)
    registry = _npm_registry(spec)
    with tempfile.TemporaryDirectory(prefix="ziro-npm-") as tmp:
        root = Path(tmp)
        # The process cwd is untrusted (a hostile checkout may hold an .npmrc
        # that redirects the registry): npm runs in a fresh dir that holds a
        # package.json (so npm looks no further up), with empty user and global
        # configs. The environment is the allowlist, so no npm_config_* leaks in.
        work = root / "work"
        work.mkdir()
        (work / "package.json").write_text("{}", encoding="utf-8")
        env = npm_isolated_env(root)
        out_dir = root / "out"
        out_dir.mkdir()
        cmd = _npm_argv(exe, ["pack", package, "--ignore-scripts", "--pack-destination", str(out_dir),
                              "--registry", registry])
        code, _out, timed_out = _run_bounded(cmd, cwd=work, timeout=NPM_TIMEOUT_S, env=env)
        if timed_out:
            raise FetchError(f"npm timed out after {NPM_TIMEOUT_S:g} s")
        if code != 0:
            raise FetchError(f"npm failed with exit code {code}")
        tarball = _newest_tarball(out_dir)
        if tarball is None:
            raise FetchError("npm pack produced no tarball")
        if tarball.stat().st_size > ARCHIVE_MAX_BYTES:
            raise FetchError("npm tarball is too large")
        staging = root / "tree"
        staging.mkdir()
        safe_extract(tarball, staging, strip_top=True)
        shutil.move(str(staging), str(dest))
    return ""


# --- the command source (ask first, D18) ---------------------------------------

def _command_argv(spec: SourceSpec) -> list[str]:
    """The argv of a command source.

    A list is used as it is; a string is tokenized and never handed to a
    shell: a shell would give a marketplace entry a way to run more than the
    text the user approved.
    """
    argv: list[str] = []
    broken = False
    if isinstance(spec.command, str):
        try:
            argv = split_command(spec.command)
        except ValueError:
            broken = True
    else:
        argv = [str(part) for part in spec.command]
    if broken:
        raise FetchError("invalid command")
    if not argv:
        raise FetchError("empty command")
    return argv


def _fetch_command(spec: SourceSpec, dest: Path) -> str:
    """Run the entry's command in an empty staging dir and keep what it wrote.

    The command runs from an argv list, in its own process group, with the
    allowlisted environment and a bounded runtime. Its output is never logged
    and never in a message.
    """
    argv = _command_argv(spec)
    dest.mkdir(parents=True, exist_ok=True)
    code, _out, timed_out = _run_bounded(argv, cwd=dest, timeout=COMMAND_TIMEOUT_S)
    if timed_out:
        raise FetchError(f"command timed out after {COMMAND_TIMEOUT_S:g} s")
    if code != 0:
        raise FetchError(f"command failed with exit code {code}")
    if _empty_dir(dest):
        raise FetchError("command produced no files")
    _strip_single_top(dest)
    return ""


# --- the entry headers helper (ask first, D60) ---------------------------------

def _run_headers_helper(cmd: str, cwd: Path | None) -> dict[str, str]:
    """Run the entry's headers helper and read the JSON object it prints.

    Fails closed: anything but one JSON object of string values is refused.
    The output holds secrets, so it is never logged, never in a message and
    never in the context of the exception.
    """
    argv: list[str] = []
    broken = False
    try:
        argv = split_command(cmd)
    except ValueError:
        broken = True
    if broken or not argv:
        raise FetchError("headersHelper failed")
    code, out, timed_out = _run_bounded(argv, cwd=cwd, timeout=HEADERS_HELPER_TIMEOUT_S)
    if timed_out or code != 0:
        raise FetchError("headersHelper failed")
    text = out.decode("utf-8", errors="replace")
    parsed: object = None
    unreadable = False
    try:
        parsed = json.loads(text)
    except Exception:  # noqa: BLE001 - ValueError, RecursionError: unreadable either way
        unreadable = True
    if unreadable or not isinstance(parsed, dict):
        raise FetchError("headersHelper failed")
    headers: dict[str, str] = {}
    for key, value in parsed.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise FetchError("headersHelper failed")
        headers[key] = value
    return headers


def fetch(
    spec: SourceSpec,
    dest: Path,
    *,
    approve: ApproveFn | None = None,
    market_dir: Path | None = None,
    allow_commands: bool = True,
    notes: list[str] | None = None,
) -> str:
    """Materialize ``spec`` into ``dest`` (which must not exist) and return the
    version hint. Raises :class:`FetchError` and nothing else.

    ``notes`` collects what was left out on the way (a Windows junction).

    ``approve`` and ``market_dir`` belong to the command and archive kinds
    (ask-first and the headers helper); the git kinds ignore them.
    ``allow_commands`` is the caller's switch for the paths where no command
    may run (the auto-update and the dependency installs, D60).
    """
    text = approval_text(spec)
    if text is not None:
        raw = _command_text(spec) if spec.kind == "command" else spec.headers_helper
        if not raw.strip():
            raise FetchError("empty command")
        if len(raw) > MAX_COMMAND_CHARS:
            raise FetchError("the command is too long to show")
        if has_control(raw):  # a command that holds a control character is refused
            raise FetchError("the command holds control characters")
        if spec.kind == "command":
            _command_argv(spec)  # an unparsable command is refused before it is asked about
        if not allow_commands:
            raise FetchError(COMMAND_NOT_ALLOWED)
        if _strict_security() or approve is None:
            raise FetchError(COMMAND_REFUSED)
        approved = False
        try:
            approved = bool(approve(text))
        except Exception:  # noqa: BLE001 - a prompt that fails is a refusal
            approved = False
        if not approved:
            raise FetchError("command not approved")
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
            hint = _fetch_local(spec, dest, notes)
        elif spec.kind == "git":
            hint = _fetch_git(spec, dest)
        elif spec.kind == "git-subdir":
            hint = _fetch_git_subdir(spec, dest)
        elif spec.kind == "archive":
            hint = _fetch_archive(spec, dest, market_dir=market_dir)
        elif spec.kind == "npm":
            hint = _fetch_npm(spec, dest)
        elif spec.kind == "command":
            hint = _fetch_command(spec, dest)
        else:
            raise FetchError(f"unsupported source kind: {spec.kind}")
    except FetchError as exc:
        error = str(exc)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, *_ARCHIVE_ERRORS) as exc:
        error = _describe(exc)
    if error is not None:
        rmtree(dest)
        # Raised outside the except block: the original error (whose argv may
        # hold a url with a token) never becomes this exception's context.
        raise FetchError(error) from None
    return hint


def fetch_marketplace_json(url: str, dest_dir: Path, *, headers: Mapping[str, str] | None = None) -> None:
    """Download a marketplace.json (D60: 5 MiB, 10 s) into ``dest_dir``.

    The file must be a JSON object; anything else is refused, so a hostile or
    broken url can never leave a half marketplace behind.
    """
    data = download(url, headers=headers, max_bytes=MARKET_JSON_MAX_BYTES, timeout=MARKET_JSON_TIMEOUT_S)
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):  # a deeply nested array
        raise FetchError("marketplace.json is not valid JSON") from None
    if not isinstance(parsed, dict):
        raise FetchError("marketplace.json is not a JSON object")
    target = dest_dir / ".claude-plugin" / "marketplace.json"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    except OSError as exc:
        raise FetchError(f"could not write marketplace.json: {_safe(str(exc))}") from None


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


# --- downloads (https only, every hop vetted, every hop pinned) ----------------


def _origin(url: str) -> tuple[str, str, int]:
    """``(scheme, host, port)`` of a url: where a header may go. Empty when unparsable."""
    try:
        parsed = urlparse(url)
        return parsed.scheme.lower(), (parsed.hostname or "").lower(), parsed.port or 443
    except ValueError:
        return "", "", 0


def vet_download_url(url: str) -> tuple[str | None, str | None]:
    """Check a download url: ``(refusal reason, vetted address)``.

    Only https is allowed, the host must not name a metadata service and every
    address it maps to must be public. The address that comes back is the one
    the caller must connect to: the request is pinned to it, so no second DNS
    lookup can swap in a refused one (DNS rebinding). Never raises.
    """
    try:
        parsed = urlparse(url)
        host = parsed.hostname
        port = parsed.port or 443
    except ValueError:
        return "invalid download url", None
    if parsed.scheme.lower() != "https":
        return "only https downloads are allowed", None
    if not host:
        return "download url has no host", None
    if host.lower() in REFUSED_HOSTNAMES:
        return f"host '{host}' is not a download target", None
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return f"host '{host}' could not be resolved", None
    vetted: list[str] = []
    for info in infos:
        addr = str(info[4][0])
        if classify_address(addr):
            return f"host '{host}' resolves to a refused address ({addr})", None
        vetted.append(addr)
    if not vetted:
        return f"host '{host}' could not be resolved", None
    return None, vetted[0]


class _Pinned(NamedTuple):
    """A pinned request: connect to the vetted address, present the name."""

    url: str
    headers: dict[str, str]
    extensions: dict[str, str]


def _pin(url: str, ip: str) -> _Pinned:
    """The request that connects to ``ip`` while presenting the original name.

    The Host header and the TLS SNI keep the hostname identity (punycode for an
    IDN, brackets for an IPv6 literal), so the server sees the name it expects
    while the socket goes to the address that was vetted (no second lookup, no
    rebinding). Raises ``UnicodeError`` for a host that has no valid IDNA form.
    """
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").encode("idna").decode("ascii")
    port = parsed.port or 443
    try:
        version = ipaddress.ip_address(ip).version
    except ValueError:
        version = 4
    netloc = f"[{ip}]:{port}" if version == 6 else f"{ip}:{port}"
    pinned = urlunparse((scheme, netloc, parsed.path, parsed.params, parsed.query, ""))
    name = f"[{host}]" if ":" in host else host
    host_header = name if port == 443 else f"{name}:{port}"
    return _Pinned(pinned, {"Host": host_header}, {"sni_hostname": host})


def policy_hop_refusal(url: str) -> str:
    """The marketplace-policy refusal for one download url or redirect hop ("" when allowed).

    Server-chosen hops are judged by the host policy only (a signed CDN url legitimately carries a
    ``sig=``, so the credential rule does not apply). Never raises."""
    if not url.lower().startswith("https://"):
        return "only https downloads are allowed"
    try:
        from ziro.plugins import marketplace

        source = {"source": "url", "url": url}
        return marketplace.check_source(source, allowlist=False) or marketplace.check_source_host(source) or ""
    except Exception:  # noqa: BLE001 - a policy check must never raise
        return "the url is not allowed by the marketplace policy"


def https_proxy_for(url: str) -> str | None:
    """The proxy the environment sends a download of ``url`` through, or ``None`` for a direct one.

    ``HTTPS_PROXY`` (or ``ALL_PROXY``) applies unless ``NO_PROXY`` matches the ORIGINAL host (the
    pinned request names an address, which no pattern would match). A setting that is not an
    ``http(s)://host[:port]`` url is a ``FetchError`` that never echoes it (it can hold a password)."""
    import urllib.request

    proxies = urllib.request.getproxies_environment()
    proxy = proxies.get("https") or proxies.get("all")
    host = urlparse(url).hostname or ""
    if not proxy or getattr(urllib.request, "proxy_bypass_environment")(host, proxies):
        return None
    try:
        parsed = urlparse(proxy if "://" in proxy else f"http://{proxy}")
        valid = parsed.scheme.lower() in ("http", "https") and bool(parsed.hostname) and (parsed.port or 1) > 0
    except ValueError:
        valid = False
    if not valid:
        raise FetchError("the HTTPS_PROXY setting is not a valid http(s) proxy url")
    return proxy if "://" in proxy else f"http://{proxy}"


def download(
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    max_bytes: int,
    timeout: float,
    hop_check: Callable[[str], str] | None = None,
) -> bytes:
    """Download a file over https (D60).

    Every hop is vetted before its request fires (a redirect target is never
    reached unchecked) and the request is pinned to the vetted address. The
    caller's headers (an entry's ``headers``) go to the entry's own origin
    (scheme, host and port) only. ``hop_check`` (url -> refusal text, "" = fine)
    runs on the url and on every redirect target before its request fires, so a
    policy that covers the first url covers where it leads too. It defaults to
    the marketplace policy (:func:`policy_hop_refusal`): no caller can forget it. The body is read undecoded (identity) and
    bounded while it streams, so neither an endless response nor a compression
    bomb can fill the disk or the memory.

    ``timeout`` is a wall clock for the whole call, DNS, connect, TLS, headers
    and body included: the work runs in a helper thread and the caller returns
    at the deadline whatever that thread is blocked on.
    """
    refusal = credential_refusal(url)
    if refusal:
        raise FetchError(refusal)
    import httpx

    if hop_check is None:
        hop_check = policy_hop_refusal
    deadline = time.monotonic() + timeout
    # trust_env off: the request goes to a pinned ADDRESS, which an environment proxy would tunnel to
    # and then fail the TLS check on (the name is gone); the proxy decision is made per hop instead.
    client = httpx.Client(transport=_HTTP_TRANSPORT, follow_redirects=False, trust_env=False)
    proxied: list[httpx.Client] = []
    outcome: list[bytes | BaseException] = []

    def proxied_client(proxy: str) -> httpx.Client:
        if not proxied:
            proxied.append(httpx.Client(
                transport=_HTTP_TRANSPORT, follow_redirects=False, trust_env=False,
                proxy=None if _HTTP_TRANSPORT is not None else proxy))
        return proxied[0]

    def work() -> None:
        try:
            outcome.append(_download(client, url, headers, max_bytes, deadline, hop_check, proxied_client))
        except BaseException as exc:  # noqa: BLE001 - handed to the caller, never raised here
            outcome.append(exc)

    worker = threading.Thread(target=work, name="ziro-download", daemon=True)
    worker.start()
    worker.join(max(deadline - time.monotonic(), 0.0))
    if worker.is_alive():
        # shortcut: the helper thread is abandoned, not interrupted; closing the
        # client ends its socket and every httpx call it makes is itself bounded.
        for c in (client, *proxied):
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass
        raise FetchError("download timed out")
    for c in (client, *proxied):
        c.close()
    result = outcome[0]
    if isinstance(result, BaseException):
        raise result
    return result


def _download(
    client: httpx.Client,
    url: str,
    headers: Mapping[str, str] | None,
    max_bytes: int,
    deadline: float,
    hop_check: Callable[[str], str] | None = None,
    proxied_client: Callable[[str], httpx.Client] | None = None,
) -> bytes:
    import httpx

    caller_headers = {str(k): str(v) for k, v in (headers or {}).items()}
    entry = _origin(url)
    current = url
    try:
        for _ in range(MAX_REDIRECTS + 1):
            if hop_check is not None:
                denied = hop_check(current)
                if denied:
                    raise FetchError(denied)
            reason, ip = vet_download_url(current)
            if reason is not None or ip is None:
                raise FetchError(reason or "download url was refused")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FetchError("download timed out")
            proxy = https_proxy_for(current) if proxied_client is not None else None
            # httpx.Headers is case-insensitive: ours replace a caller's Host or
            # Accept-Encoding of any spelling instead of sitting beside it.
            send = httpx.Headers(caller_headers if _origin(current) == entry else {})
            if proxy is not None and proxied_client is not None:
                # Through a proxy the request names the HOST (the TLS check needs the name, and the
                # proxy resolves it): the target was vetted above, but it cannot be pinned.
                hop_client, hop_url, extensions = proxied_client(proxy), current, {}
            else:
                target = _pin(current, ip)
                send.update(target.headers)
                hop_client, hop_url, extensions = client, target.url, target.extensions
            send["Accept-Encoding"] = "identity"
            with hop_client.stream(
                "GET",
                hop_url,
                headers=send,
                extensions=extensions,
                timeout=httpx.Timeout(remaining),
            ) as resp:
                if resp.status_code in _REDIRECT_STATUS and resp.headers.get("location"):
                    current = urljoin(current, resp.headers["location"])
                    continue
                if not 200 <= resp.status_code < 300:
                    raise FetchError(f"download failed: HTTP {resp.status_code}")
                if resp.headers.get("content-encoding", "identity").strip().lower() not in ("", "identity"):
                    # httpx would decode it with no bound on the output.
                    raise FetchError("download refused: the response has a content-encoding")
                data = bytearray()
                for chunk in resp.iter_raw():
                    data.extend(chunk)
                    if len(data) > max_bytes:
                        raise FetchError("download too large")
                    if time.monotonic() >= deadline:
                        raise FetchError("download timed out")
                return bytes(data)
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:
        # The transport failed (a refused connection, a TLS error, a timeout).
        # The message names the failure, never the url (it can hold a token).
        raise FetchError(f"download failed: {type(exc).__name__}") from None
    raise FetchError("too many redirects")


# --- extraction (nothing may escape the staging directory) ---------------------


@dataclass(frozen=True)
class _Member:
    """One archive member: its safe name, its size and whether it is a dir.

    ``ref`` is the archive's own entry object (``ZipInfo`` or ``TarInfo``): the
    extraction reads exactly this entry, never "the entry with this name".
    """

    name: str
    target: str
    size: int
    is_dir: bool
    executable: bool
    ref: object


def _add_member(members: list[_Member], seen: set[str], member: _Member) -> None:
    """Collect a member, refusing the 100,001st and a second one for the same target."""
    key = member.target.casefold()  # a case-insensitive filesystem folds these together
    if key in seen:
        raise FetchError(f"archive has duplicate entries: {_safe(member.name)}")
    seen.add(key)
    members.append(member)
    if len(members) > MAX_ENTRIES:
        raise FetchError("archive has too many entries")


def _check_zip_directory(archive: Path) -> None:
    """Refuse a zip whose end record announces too many entries, before ``ZipFile`` parses them.

    ``ZipFile`` builds a ``ZipInfo`` for every central directory entry up front, so
    the count and the directory size are read from the end-of-central-directory
    record first (and from its zip64 twin when the 16/32 bit fields overflow).
    """
    try:
        with archive.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            tail_len = min(size, 22 + 65535)
            fh.seek(size - tail_len)
            tail = fh.read(tail_len)
            at = tail.rfind(b"PK\x05\x06")
            if at < 0 or len(tail) - at < 22:
                raise FetchError("could not read the archive: not a zip file")
            entries, directory = struct.unpack("<HL", tail[at + 10 : at + 16])
            if (entries == 0xFFFF or directory == 0xFFFFFFFF) and at >= 20 and tail[at - 20 : at - 16] == b"PK\x06\x07":
                offset = struct.unpack("<Q", tail[at - 12 : at - 4])[0]
                fh.seek(offset)
                record = fh.read(56)
                if len(record) < 56 or record[:4] != b"PK\x06\x06":
                    raise FetchError("could not read the archive: bad zip64 record")
                entries, directory = struct.unpack("<QQ", record[32:48])
    except (OSError, struct.error):
        raise FetchError("could not read the archive") from None
    if entries > MAX_ENTRIES or directory > MAX_ZIP_DIRECTORY_BYTES:
        raise FetchError("archive has too many entries")


def _zip_members(archive: Path) -> list[_Member]:
    """The members of a zip, refusing a link, a device file or a duplicate."""
    members: list[_Member] = []
    seen: set[str] = set()
    _check_zip_directory(archive)
    try:
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise FetchError(f"archive contains a link: {_safe(info.filename)}")
                if stat.S_ISCHR(mode) or stat.S_ISBLK(mode) or stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode):
                    raise FetchError(f"archive contains a device file: {_safe(info.filename)}")
                _add_member(
                    members,
                    seen,
                    _Member(
                        info.filename,
                        _member_name(info.filename),
                        int(info.file_size),
                        info.is_dir(),
                        bool(mode & stat.S_IXUSR),
                        info,
                    ),
                )
    except FetchError:
        raise
    except _ARCHIVE_ERRORS as exc:
        raise FetchError(f"could not read the archive: {_safe(str(exc))}") from None
    except Exception as exc:  # noqa: BLE001 - a corrupt archive is a FetchError, never a crash
        raise FetchError(f"could not read the archive: {_safe(str(exc))}") from None
    return members


def _tar_members(archive: Path) -> list[_Member]:
    """The members of a tar, refusing a link, a device file or a duplicate.

    The headers are read one at a time (never ``getmembers``), so the entry cap
    stops the walk at entry 100,001 instead of after every header is in memory.
    """
    members: list[_Member] = []
    seen: set[str] = set()
    try:
        with tarfile.open(archive, mode="r:*") as tf:
            for info in tf:
                if info.issym() or info.islnk():
                    raise FetchError(f"archive contains a link: {_safe(info.name)}")
                if info.isdev() or info.isfifo():
                    raise FetchError(f"archive contains a device file: {_safe(info.name)}")
                _add_member(
                    members,
                    seen,
                    _Member(
                        info.name,
                        _member_name(info.name),
                        int(info.size),
                        info.isdir(),
                        bool(info.mode & stat.S_IXUSR),
                        info,
                    ),
                )
    except FetchError:
        raise
    except _ARCHIVE_ERRORS as exc:
        raise FetchError(f"could not read the archive: {_safe(str(exc))}") from None
    except Exception as exc:  # noqa: BLE001 - a corrupt archive is a FetchError, never a crash
        raise FetchError(f"could not read the archive: {_safe(str(exc))}") from None
    return members


def _member_name(name: str) -> str:
    """A member name that cannot escape the destination."""
    candidate = name.rstrip("/").removeprefix("./")
    try:
        return check_rel_path(candidate)
    except UnsafePathError:
        raise FetchError(f"archive entry escapes the plugin directory: {_safe(name)}") from None


def _check_member_caps(members: list[_Member], archive_size: int) -> None:
    """The entry count, the file size, the total size and the ratio (D60)."""
    if len(members) > MAX_ENTRIES:
        raise FetchError("archive has too many entries")
    total = 0
    for member in members:
        if member.size > MAX_FILE_BYTES:
            raise FetchError(f"archive entry is too large: {_safe(member.name)}")
        total += member.size
        if total > MAX_TOTAL_BYTES:
            raise FetchError("archive is too large")
    if total / max(archive_size, 1) > MAX_RATIO:
        raise FetchError("archive compression ratio too high")


def _write_member(dest: Path, member: _Member, source: IO[bytes], limit: int) -> int:
    """Write one member into ``dest``, bounded by ``limit`` bytes.

    The mode is never taken from the archive: a file is ``0o644``, or ``0o755``
    when the archive marked it executable (a hook script, ``bin/*``). No setuid,
    setgid, sticky or group/world-writable bit survives.
    """
    target = dest / member.target
    target.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with target.open("wb") as fh:
        while True:
            chunk = source.read(CHUNK_BYTES)
            if not chunk:
                break
            written += len(chunk)
            if written > limit:
                raise FetchError(f"archive entry is too large: {_safe(member.name)}")
            fh.write(chunk)
    target.chmod(0o755 if member.executable else 0o644)
    return written


def _extract_zip(archive: Path, dest: Path, members: list[_Member]) -> None:
    total = 0
    with zipfile.ZipFile(archive) as zf:
        for member in members:
            if member.is_dir:
                (dest / member.target).mkdir(parents=True, exist_ok=True)
                continue
            with zf.open(cast(zipfile.ZipInfo, member.ref)) as source:
                total += _write_member(dest, member, source, min(MAX_FILE_BYTES, MAX_TOTAL_BYTES - total))


def _extract_tar(archive: Path, dest: Path, members: list[_Member]) -> None:
    total = 0
    with tarfile.open(archive, mode="r:*") as tf:
        for member in members:
            if member.is_dir:
                (dest / member.target).mkdir(parents=True, exist_ok=True)
                continue
            source = tf.extractfile(cast(tarfile.TarInfo, member.ref))
            if source is None:
                continue
            with source:
                total += _write_member(dest, member, source, min(MAX_FILE_BYTES, MAX_TOTAL_BYTES - total))


def _strip_single_top(dest: Path) -> None:
    """A single top level directory becomes the plugin root.

    The top is renamed aside first, so a child with the same name as the top
    (``x/x/plugin.json``) cannot collide with it. Any failure raises (the caller
    removes the tree and reports it): the content is never silently dropped.
    """
    entries = list(dest.iterdir())
    if len(entries) != 1:
        return
    top = entries[0]
    if top.is_symlink() or not top.is_dir():
        return
    aside = top.rename(dest / ".ziro-strip-top") if top.name != ".ziro-strip-top" else top
    for child in list(aside.iterdir()):
        shutil.move(str(child), str(dest / child.name))
    aside.rmdir()


def safe_extract(archive: Path, dest: Path, *, strip_top: bool = True) -> None:
    """Extract an archive into ``dest`` without letting anything escape it.

    Every member name must be a safe relative path, links and device files are
    refused, and the entry count, the file size, the total size and the
    compression ratio are capped (D60). The members are written one by one
    (never ``extractall``), so a member can never land outside ``dest``.
    """
    try:
        is_zip = zipfile.is_zipfile(archive)
    except (OSError, RuntimeError, ValueError):
        is_zip = False
    if is_zip:
        members = _zip_members(archive)
    else:
        members = _tar_members(archive)
    try:
        archive_size = archive.stat().st_size
    except OSError:
        archive_size = 0
    _check_member_caps(members, archive_size)

    created = not dest.exists()
    try:
        dest.mkdir(parents=True, exist_ok=True)
        base = dest.resolve()
        for member in members:
            target = dest / member.target
            try:
                resolved = target.resolve()
            except (OSError, RuntimeError):
                raise FetchError(f"archive entry escapes the plugin directory: {_safe(member.name)}") from None
            if resolved == base or not resolved.is_relative_to(base):
                raise FetchError(f"archive entry escapes the plugin directory: {_safe(member.name)}")
        if is_zip:
            _extract_zip(archive, dest, members)
        else:
            _extract_tar(archive, dest, members)
        if strip_top:
            _strip_single_top(dest)
    except FetchError:
        if created:
            force_rmtree(dest, ignore_errors=True)
        raise
    except _ARCHIVE_ERRORS as exc:
        if created:
            force_rmtree(dest, ignore_errors=True)
        raise FetchError(f"could not extract the archive: {_safe(str(exc))}") from None
    except Exception as exc:  # noqa: BLE001 - a corrupt archive is a FetchError, never a crash
        if created:
            force_rmtree(dest, ignore_errors=True)
        raise FetchError(f"could not extract the archive: {_safe(str(exc))}") from None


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
    exe = which_on_path("ssh")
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
