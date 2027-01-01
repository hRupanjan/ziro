"""F10 Shell Execution — the ``run_shell`` deferred tool + its safety machinery.

The tool body is dumb: it asks a pure ``ShellGate`` for a verdict, then hands the
approved command to an executor (host ``create_subprocess_shell`` by default, or a
pluggable sandbox launcher via ``create_subprocess_exec`` when ``mode=sandbox``).
Every tool-local safety decision lives in ``ShellGate``; the executor is the swap
point between host and sandbox. The real security boundary is the F06 permission
gate + HITL that wraps every tool call (``ziro/graph/nodes.py``) — ``ShellGate`` is
a footgun backstop, not a containment layer.

Defense in depth:
    load denylist  →  F06 permission (ask+HITL)  →  ShellGate  →  Executor (host|sandbox)
"""

from __future__ import annotations

import asyncio
import functools
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Annotated

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool
from loguru import logger

from ziro.core.background import resolve_background
from ziro.core.cmdline import split_command
from ziro.core.paths import (
    WORKSPACE_ROOT,
    resolve_scratch_dir,
    resolve_user_root,
    resolve_workspace_data_dir,
)
from ziro.core.proctree import kill_tree as _kill_tree
from ziro.core.rmtree import remove_file
from ziro.core.safepath import which_on_path
from ziro.permissions.commands import FORCE_SANDBOX_KEY
from ziro.sandbox.models import (
    SandboxBackend,
    SandboxPolicy,
    SandboxUnavailable,
    unavailable_message,
)
from ziro.sandbox.policy import build_policy, process_scratch
from ziro.sandbox.select import resolve_backend
from ziro.tools.shell_models import GateDecision, ShellConfig

if TYPE_CHECKING:
    from ziro.modes.models import ModeSpec
    from ziro.permissions.models import PermissionPolicy

# F27: Git Bash install locations probed on Windows when interpreter=="bash" and no
# explicit bash_path is set. First hit wins; WSL is the final fallback.
_WIN_BASH_CANDIDATES = (
    r"C:\Program Files\Git\bin\bash.exe",
    r"C:\Program Files\Git\usr\bin\bash.exe",
    r"C:\Program Files (x86)\Git\bin\bash.exe",
)


@functools.cache
def _wsl_has_distro() -> bool:
    """True when WSL has a distro: ``wsl.exe`` ships with Windows even without one (#235)."""
    try:
        done = subprocess.run(["wsl", "-l", "-q"], capture_output=True, stdin=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0 and bool(done.stdout.replace(b"\0", b"").strip())  # the output is UTF-16


def _is_wsl_launcher(bash: str) -> bool:
    """``System32\\bash.exe`` and the one under ``WindowsApps`` only start WSL."""
    return any(part.lower() in ("system32", "windowsapps") for part in PureWindowsPath(bash).parts[:-1])


def _resolve_bash(cfg: ShellConfig) -> list[str]:
    """Return the argv PREFIX that runs a command string through bash, ``-lc`` last.

    The command is appended by the caller as a SINGLE argv element, so bash — not
    the host shell — does the tokenizing. Identical quoting/heredoc semantics on
    every OS; the only platform-specific part is *locating* bash. Raises when no
    bash exists so ``run_shell`` returns a clean, actionable error instead of
    silently falling back to cmd.exe."""
    if cfg.bash_path:
        return [cfg.bash_path, "-lc"]
    if os.name != "nt":
        return [shutil.which("bash") or "/bin/bash", "-lc"]
    for p in _WIN_BASH_CANDIDATES:
        if Path(p).exists():
            return [p, "-lc"]
    found = which_on_path("bash")
    if found and not _is_wsl_launcher(found):
        return [found, "-lc"]
    if (found or shutil.which("wsl")) and _wsl_has_distro():
        return [found, "-lc"] if found else ["wsl", "bash", "-lc"]
    raise RuntimeError(
        "interpreter=bash but no bash was found. Install Git for Windows or WSL, "
        "or set shell_policy.bash_path, or use interpreter=host."
    )


def bash_arg(command: str, *, windows: bool = os.name == "nt") -> str:
    """The command as the ONE argv element after ``bash -c``, safe to hand to ``CreateProcess``.

    Python turns an argv list into a Windows command line with ``list2cmdline``, which quotes an
    argument only when it holds a space or a tab; otherwise each ``"`` becomes a bare ``\\"``. The MSYS
    runtime of Git Bash does not unescape that outside quotes, so ``"${CLAUDE_PLUGIN_ROOT}/hooks/run.sh"``
    reached bash as an unbalanced quote (``unexpected EOF while looking for matching``) and a plugin
    hook, or a model command, that is one quoted word silently never ran. A trailing space makes
    ``list2cmdline`` wrap the argument, and bash ignores it. Any one-word command gets it (``*.py`` is a glob
    the MSYS runtime would expand itself when the argument is left bare)."""
    if windows and command and " " not in command and "\t" not in command:
        return command + " "
    return command


def _to_bash_path(p: str) -> str:
    """Convert a host path to a bash-usable path. On Windows, ``C:\\a\\b`` becomes
    the MSYS/Git-Bash form ``/c/a/b`` (backslashes → forward slashes, drive letter
    lowercased and moved under root). POSIX paths pass through unchanged. Used to
    ``cd`` a persistent session into a resolved cwd without tripping bash escaping."""
    if os.name != "nt":
        return p
    q = p.replace("\\", "/")
    if len(q) >= 2 and q[1] == ":":
        q = "/" + q[0].lower() + q[2:]
    return q


def _cap_shell_output(text: str, max_bytes: int) -> tuple[str, bool]:
    """Bound a stream's size at the SOURCE (the ``_cap_tool_text`` philosophy,
    ``nodes.py``). Byte-based. Returns ``(capped_text, was_truncated)``."""
    raw = text.encode("utf-8", "replace")
    if len(raw) <= max_bytes:
        return text, False
    head = raw[:max_bytes].decode("utf-8", "ignore")
    dropped = len(raw) - max_bytes
    return (
        head + f"\n\n[...truncated {dropped} bytes: output exceeded {max_bytes}...]",
        True,
    )


def _scrub_env(passthrough: list[str]) -> dict:
    """Only ``passthrough`` env vars reach the child — secrets are not inherited."""
    return {k: os.environ[k] for k in passthrough if k in os.environ}


# D53: the env var that carries the plugin ``bin/`` dirs of one shell call. The
# dirs travel in their OWN var (not in PATH) because the command extends the
# PATH it really has: a login shell (``bash -lc``) sources the user's profile,
# which may REPLACE the inherited PATH and drop the dirs.
PLUGIN_BIN_ENV = "ZIRO_PLUGIN_BIN"


def _path_export(cfg: ShellConfig) -> bool:
    """Whether the command runs through a POSIX shell that can extend its own PATH.

    ``bash -lc`` is a LOGIN shell: it sources ``/etc/profile`` and the user's
    ``~/.profile``, and a profile that ASSIGNS PATH replaces the inherited value,
    so a plugin ``bin/`` that was only in the environment would be dropped (the
    model then gets "command not found" for every plugin tool). The dirs are
    therefore appended inside the command, after the profile ran.

    That holds on WINDOWS too: the default interpreter there is still bash (Git
    Bash / MSYS, resolved by ``_resolve_bash``), and it is a login shell with
    exactly the same profile problem. The export is POSIX (``export PATH=...``
    with ``:`` as the separator), so the Windows paths are converted to their
    bash form (``C:\\x`` -> ``/c/x``) on the way in.

    cmd.exe and PowerShell cannot ``export`` and a direct exec has no shell at
    all: those paths carry the dirs in the environment instead (see ``_prep``)."""
    if cfg.mode == "sandbox":
        return False
    if cfg.interpreter == "bash":
        return True
    if os.name == "nt":
        return False
    return cfg.use_shell  # host mode with a real shell (/bin/sh)


def _with_plugin_path(env: dict, command: str) -> str:
    """The command, prefixed with the PATH export that offers the plugin dirs.

    The dirs are APPENDED, so a plugin binary can never shadow a system command.
    The prefix is Ziro's own text: the gate, the denylist and the audit see the
    raw command."""
    quoted = _quoted_plugin_bins(env)
    if not quoted:
        return command
    return f'export PATH="$PATH"{quoted}; {command}'


def _quoted_plugin_bins(env: dict) -> str:
    """The plugin dirs of this call, as quoted shell words for the PATH export.

    A plugin directory name is plugin-controlled, so it is quoted like any other
    shell word: a name with a space or a metacharacter must not become syntax.
    Each dir is a separate word after the closing quote of ``"$PATH"``, so the
    quotes are shell syntax and never part of the PATH value."""
    raw = env.get(PLUGIN_BIN_ENV)
    if not isinstance(raw, str) or not raw:
        return ""
    return _quote_bin_dirs(raw)


def _quote_bin_dirs(raw: str) -> str:
    """The dirs of a joined ``PLUGIN_BIN_ENV`` value, quoted as PATH words.

    The env var holds NATIVE paths joined with the native separator, but the
    export is POSIX: on Windows the dirs are converted to their bash form
    (``C:\\x`` -> ``/c/x``) and separated by ``:`` (the PATH separator bash
    reads). A plugin directory name is plugin-controlled, so it is quoted like
    any other shell word."""
    parts = [part for part in raw.split(os.pathsep) if part]
    if os.name == "nt":
        parts = [_to_bash_path(part) for part in parts]
    return "".join(
        f":{shlex.quote(part)}" for part in parts
    )


def _plugin_path_command(cfg: ShellConfig, env: dict, command: str) -> str:
    """The command as it reaches the shell: the PATH export, when the shell can
    run one (see ``_path_export``)."""
    if not _path_export(cfg):
        return command
    return _with_plugin_path(env, command)


@functools.lru_cache(maxsize=1)
def _npm_global_root() -> str | None:
    """``npm root -g``, or None without npm. Node never searches the global
    ``node_modules`` on its own, so a scratch script could not ``require`` a
    package the task installed with ``npm install -g``."""
    npm = which_on_path("npm")
    if npm is None:
        return None
    try:
        out = subprocess.run(
            [npm, "root", "-g"], capture_output=True, text=True, timeout=15
        )
    except (OSError, subprocess.SubprocessError):
        return None
    root = out.stdout.strip()
    return root if out.returncode == 0 and root else None


def _tail_file(path: "Path | None", offset: int, max_bytes: int | None = None) -> tuple[str, int]:
    """Read ``path`` from ``offset`` to EOF; return (decoded_text, new_offset).
    Used by both a live file-mode BackgroundShell and a reattached one to read the
    output a redirected child writes. Missing/unreadable file → ("", offset).

    ``max_bytes`` bounds the READ at the source: at most that many bytes are
    read and the offset advances by what was actually read, so the rest of the
    delta is left for the next read. A flooding producer therefore never moves
    its whole output into the heap at once."""
    data, new_offset = _tail_bytes(path, offset, max_bytes)
    return data.decode("utf-8", "replace").replace("\r\n", "\n"), new_offset


def _tail_bytes(path: "Path | None", offset: int, max_bytes: int | None = None) -> tuple[bytes, int]:
    """The raw bytes of ``_tail_file`` (no decoding): ``(data, new_offset)``."""
    if path is None or not Path(path).exists():
        return b"", offset
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read() if max_bytes is None else f.read(max_bytes)
    except Exception:  # noqa: BLE001
        return b"", offset
    return data, offset + len(data)


def _has_more_bytes(path: "Path | None", offset: int) -> bool:
    """Whether the file holds more bytes after ``offset``."""
    if path is None:
        return False
    try:
        return Path(path).stat().st_size > offset
    except OSError:
        return False


# F27 Phase 4: unique end-of-command marker. bash echoes it with the exit code so
# the reader knows the command finished and can recover ``$?``. Chosen to be
# vanishingly unlikely to appear in real output.
_SENTINEL_RE = re.compile(r"^__DA_EOF__(-?\d+)__$")


class PersistentBashSession:
    """A long-lived ``bash -li`` process fed commands over stdin (F27 Phase 4).

    After each command we write a ``printf`` that echoes a unique sentinel plus the
    command's ``$?``; the reader consumes stdout (stderr is merged in) until that
    sentinel line, recovering the output and exit code. ``cd``/exported vars/venvs
    therefore persist across ``run`` calls — the Claude-Code "the shell remembers"
    behavior. Bound to one ``thread_id`` by the module registry; never shared.

    Not a security boundary: the F06 gate + denylist still vet every command before
    it reaches ``run``. A poisoned env var or ``cd`` persists within the thread only,
    and the process is killed on timeout or thread teardown.
    """

    def __init__(self, bash_prefix: list[str], root: str, env: dict, timeout_s: float):
        # bash_prefix is e.g. ["/usr/bin/bash", "-lc"] from _resolve_bash; we run the
        # interactive REPL instead, so keep only the executable + login flag.
        self._exe = bash_prefix[0]
        self._root = root
        self._env = env
        self._timeout = timeout_s
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        # What the session was spawned with: the inherited PATH and the plugin
        # bin/ dirs (D53). A login profile may REPLACE the inherited PATH, so
        # the plugin bin/ dirs are appended inside the session (after the
        # profile ran), not in the environment.
        self._base_path = env.get("PATH")
        self._plugin_bins = env.get(PLUGIN_BIN_ENV)

    async def _ensure(self) -> asyncio.subprocess.Process:
        if self._proc is not None and self._proc.returncode is None:
            return self._proc
        kwargs: dict = dict(
            cwd=self._root,
            env=self._env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,  # merge so the sentinel rides one stream
        )
        if os.name != "nt":
            kwargs["start_new_session"] = True
        else:
            kwargs["creationflags"] = 0x00000200  # CREATE_NEW_PROCESS_GROUP
        # -l sources login profiles (parity); NO -i. A non-interactive bash reading
        # commands from the stdin pipe stays alive and persists cd/vars across them,
        # but does NOT run PS1/PROMPT_COMMAND between commands — which in interactive
        # mode would clobber $? and inject prompt noise into the captured stream.
        self._proc = await asyncio.create_subprocess_exec(self._exe, "-l", **kwargs)
        # Drain any interactive/login banner + job-control warnings emitted before the
        # first real command by running a no-op through the same protocol.
        await self._run_locked(":")
        # The login profile has run by now, and it may have REPLACED the PATH: the
        # plugin bin/ dirs are appended here (after the profile), so they are on
        # the PATH of every later command of this session.
        await self._run_locked(self._path_command())
        return self._proc

    def _path_command(self) -> str:
        """The one command that fixes the session's PATH.

        The plugin dirs are appended to whatever PATH the login profile left, so
        they are on the PATH of every later command of this session."""
        bins = self._plugin_bins
        quoted = _quote_bin_dirs(bins) if isinstance(bins, str) else ""
        if quoted:
            return f'export PATH="$PATH"{quoted}'
        return ":"

    async def _run_locked(self, command: str) -> tuple[str, int]:
        proc = self._proc
        assert proc is not None and proc.stdin is not None and proc.stdout is not None
        # printf on its own line so a command with no trailing newline still terminates;
        # %s carries $? from the *command*, captured before printf runs.
        payload = f"{command}\nprintf '\\n__DA_EOF__%s__\\n' \"$?\"\n"
        proc.stdin.write(payload.encode("utf-8"))
        await proc.stdin.drain()

        lines: list[str] = []
        code = 0

        async def _read() -> None:
            nonlocal code
            assert proc.stdout is not None
            while True:
                raw = await proc.stdout.readline()
                if not raw:  # EOF — process died
                    raise RuntimeError("bash session ended unexpectedly")
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                m = _SENTINEL_RE.match(line)
                if m:
                    code = int(m.group(1))
                    return
                lines.append(line)

        await asyncio.wait_for(_read(), timeout=self._timeout)
        # The final captured line before the sentinel is the blank printf prefix — drop
        # one trailing empty line so output matches the oneshot path.
        if lines and lines[-1] == "":
            lines.pop()
        return "\n".join(lines), code

    async def run(self, command: str, cwd: str | None) -> tuple[str, int]:
        """Run one command in the session. Serialized by a per-session lock (a turn
        never issues concurrent shell calls, but the lock makes it safe regardless)."""
        async with self._lock:
            await self._ensure()
            full = command
            if cwd:
                full = f"cd -- {shlex.quote(_to_bash_path(cwd))} && {command}"
            try:
                return await self._run_locked(full)
            except BaseException:
                # The command was interrupted before its sentinel arrived — a /stop
                # cancel (CancelledError), a timeout, or the child dying mid-command.
                # The bash child is still running the command AND the stdout stream is
                # now out of sync with the sentinel protocol, so this process can never
                # be trusted again: reusing it makes the NEXT call read THIS command's
                # leftover output (repro: "stop stopped working" — the stopped command
                # keeps bleeding through). Kill it so _ensure() respawns a clean process
                # on the next call; re-raise so the cancel/timeout still aborts the turn.
                self.close()
                raise

    def matches(self, env: dict) -> bool:
        """Whether this session still runs with the environment this call wants.

        The login profile is a host constant, so the two things that can change
        between calls are the inherited PATH and the plugin bin/ set (D53)."""
        return (
            self._base_path == env.get("PATH")
            and self._plugin_bins == env.get(PLUGIN_BIN_ENV)
        )

    def close(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            _kill_tree(self._proc)
        self._proc = None


# Module-level registry: one session per (thread_id, session-key). Process-lifetime.
_SESSIONS: dict[str, PersistentBashSession] = {}


# read_shell(wait_s=...) blocks the turn at most this long per call. One wait instead
# of a sleep-and-poll loop, which re-sends the whole conversation on every poll.
MAX_READ_WAIT_S = 600.0


async def _wait_finished(bg: "BackgroundShell | ReattachedBackgroundShell", wait_s: float) -> None:
    """Return when ``bg`` has finished or ``wait_s`` has passed. Never kills it: the
    wait is shielded inside ``BackgroundShell.wait``; a reattached shell (no
    process handle) is polled."""
    if isinstance(bg, BackgroundShell):
        try:
            await asyncio.wait_for(bg.wait(), wait_s)
        except asyncio.TimeoutError:
            pass
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_s
    while bg.running and loop.time() < deadline:
        await asyncio.sleep(min(1.0, deadline - loop.time()))


class BackgroundShell:
    """A detached command whose output is drained live into a buffer (Claude-Code
    ``run_in_background`` + ``BashOutput`` parity).

    ``run_shell(background=True)`` returns a handle immediately while the process
    keeps running; ``read_shell`` returns whatever has accumulated *since the last
    read* plus the running/done status and exit code, and ``kill_shell`` stops a
    runaway. A dedicated drain task per stream is mandatory: if nobody reads the
    pipe, the ~64KB OS pipe buffer fills and the child blocks forever. A ``wait()``
    task tracks exit reliably (``proc.returncode`` alone can lag behind stream EOF).

    Not a security boundary: the same F06 gate + ``ShellGate`` vetted the command
    before it ever spawned. Killed on thread teardown via ``close_bash_session``.
    """

    def __init__(
        self,
        proc: asyncio.subprocess.Process,
        command: str,
        cap: int,
        out_file: "Path | None" = None,
        err_file: "Path | None" = None,
        meta: "dict | None" = None,
        bg_dir: "Path | None" = None,
    ):
        self._proc = proc
        self.command = command
        self.pid = proc.pid
        self.out_file = out_file
        self.err_file = err_file
        self._meta = meta
        self._bg_dir = bg_dir
        self.persist = meta is not None
        # Two modes:
        #  - FILE mode (persist_background): the child was spawned with its
        #    stdout/stderr redirected straight to out_file/err_file (see _spawn), so
        #    it writes to disk directly and SURVIVES our death — a PIPE child would
        #    take SIGPIPE on its next write once our read end closed. We only TAIL
        #    the files here; there is no drain task and no pipe.
        #  - PIPE mode (non-persist): the classic in-memory drain+buffer for live
        #    BashOutput-style streaming, killed on teardown.
        self._file_mode = self.persist and out_file is not None
        self._out_read = 0
        self._err_read = 0
        self._lock = asyncio.Lock()
        self._waiter = asyncio.ensure_future(proc.wait())
        self._closed = False
        if self.persist:
            from ziro.tools import bg_shell_store

            assert bg_dir is not None and meta is not None  # persist ⇒ both set
            bg_shell_store.write_record(bg_dir, {**meta, "status": "running"})
            self._waiter.add_done_callback(self._persist_exit)
        if self._file_mode:
            self._drains: list = []
        else:
            self._cap = cap  # ponytail: per-stream buffer ceiling; oldest kept, rest dropped
            self._out = bytearray()
            self._err = bytearray()
            self._out_dropped = False
            self._err_dropped = False
            self._drains = [
                asyncio.ensure_future(self._drain(proc.stdout, self._out, "out")),
                asyncio.ensure_future(self._drain(proc.stderr, self._err, "err")),
            ]
        # Set True only when the run actually becomes detached: at a detached
        # spawn, or at escalation. A run awaited inline stays False so it never
        # consumes the max_background budget.
        self.detached = False

    def _persist_exit(self, task) -> None:
        """Fired when the wait task completes. A natural process exit → rewrite the
        record 'finished' + exit code. A cancellation (``close``/``kill_shell``
        dropped the shell) → delete the record, it is gone."""
        from ziro.tools import bg_shell_store

        assert self._meta is not None and self._bg_dir is not None
        if task.cancelled():
            bg_shell_store.delete_record(self._bg_dir, self._meta["handle"])
            return
        bg_shell_store.write_record(
            self._bg_dir,
            {**self._meta, "status": "finished", "exit_code": self._proc.returncode},
        )

    async def _drain(self, stream, buf: bytearray, which: str) -> None:
        if stream is None:
            return
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                return
            async with self._lock:
                if len(buf) < self._cap:
                    buf.extend(chunk[: self._cap - len(buf)])
                    if len(buf) >= self._cap:
                        setattr(self, f"_{which}_dropped", True)

    @property
    def running(self) -> bool:
        # A closed shell is killed: its waiter only finishes on the next loop turn, which must not show as running
        return not self._closed and not self._waiter.done()

    @property
    def exit_code(self) -> int | None:
        return self._proc.returncode

    async def wait(self) -> int | None:
        """Block until the process exits AND its drain tasks have finished.

        Waiting on process exit alone is not enough: the drains may still hold
        unread bytes, and the inline caller reads the buffer immediately after
        this returns. ``shield`` keeps the shared waiter and drains alive when
        the CALLER is cancelled (the escalation path wraps this in wait_for).
        """
        await asyncio.shield(self._waiter)
        if self._drains:
            await asyncio.shield(
                asyncio.gather(*self._drains, return_exceptions=True)
            )
        return self._proc.returncode

    async def read_all(self, max_bytes: int) -> tuple[str, str]:
        """Full stdout/stderr since spawn, ignoring the incremental read offsets
        that ``read_new`` maintains. Used by the inline path, which returns
        everything in one block."""
        if self._file_mode:
            out_txt, _ = _tail_file(self.out_file, 0)
            err_txt, _ = _tail_file(self.err_file, 0)
        else:
            async with self._lock:
                out_raw = bytes(self._out)
                err_raw = bytes(self._err)
            out_txt = out_raw.decode("utf-8", "replace").replace("\r\n", "\n")
            err_txt = err_raw.decode("utf-8", "replace").replace("\r\n", "\n")
        out_s, _ = _cap_shell_output(out_txt, max_bytes)
        err_s, _ = _cap_shell_output(err_txt, max_bytes)
        return out_s, err_s

    async def read_new(self, max_bytes: int) -> tuple[str, str, bool, int | None]:
        """Return (new_stdout, new_stderr, running, exit_code) since the last read.

        The READ is bounded at the source: at most ``max_bytes`` bytes are read
        from the offset and the offset advances by what was actually read, so a
        flooding producer never moves its whole output into the heap. The rest
        is left for the next read (the caller is told that more is pending)."""
        more = False
        if self._file_mode:
            out_txt, self._out_read = _tail_file(self.out_file, self._out_read, max_bytes)
            err_txt, self._err_read = _tail_file(self.err_file, self._err_read, max_bytes)
            more = _has_more_bytes(self.out_file, self._out_read) or _has_more_bytes(
                self.err_file, self._err_read
            )
        else:
            async with self._lock:
                out = bytes(self._out[self._out_read :])
                err = bytes(self._err[self._err_read :])
                self._out_read = len(self._out)
                self._err_read = len(self._err)
            out_txt = out.decode("utf-8", "replace").replace("\r\n", "\n")
            err_txt = err.decode("utf-8", "replace").replace("\r\n", "\n")
        out_s, _ = _cap_shell_output(out_txt, max_bytes)
        err_s, _ = _cap_shell_output(err_txt, max_bytes)
        if more:
            out_s += (
                f"\n[...more output pending: the delta is read in {max_bytes}-byte chunks]"
            )
        code = None if self.running else self._proc.returncode
        return out_s, err_s, self.running, code

    async def read_new_raw(self, max_bytes: int) -> tuple[bytes, bytes, bool, int | None]:
        """``read_new`` for a machine reader (the plugin monitors): the raw bytes
        of the file-mode streams, bounded the same way, with NO human-facing
        footer and no decoding. A multi-byte character cut by the bound is the
        reader's to finish (an incremental decoder), and the caller reads again
        until nothing is left."""
        out, self._out_read = _tail_bytes(self.out_file, self._out_read, max_bytes)
        err, self._err_read = _tail_bytes(self.err_file, self._err_read, max_bytes)
        code = None if self.running else self._proc.returncode
        return out, err, self.running, code

    def close(self) -> None:
        """Kill the process + cancel tasks. The done-callback then deletes the meta
        record (a killed shell is gone). Used by kill_shell and non-persist
        teardown; a persist shell that should SURVIVE teardown is dropped from the
        registry without close() (see close_bash_session)."""
        self._closed = True
        if self._proc.returncode is None:
            _kill_tree(self._proc)
        for t in (*self._drains, self._waiter):
            t.cancel()

    def kill_leftovers(self) -> None:
        """Kill what the leader left behind: it exited (and was reaped), but a
        child it backgrounded keeps running in the same group."""
        _kill_tree(self._proc)


# Module-level registry: {thread_id: {handle: BackgroundShell|ReattachedBackgroundShell}}.
# Both share the read_new/close/persist surface read_shell/kill_shell use.
_BG: dict[str, dict[str, "BackgroundShell | ReattachedBackgroundShell"]] = {}
_BG_SEQ: dict[str, int] = {}


def _next_bg_handle(thread_id: str) -> str:
    """Reserve the next ``bg_N`` handle for a thread (so file names can be built
    before the shell is constructed)."""
    n = _BG_SEQ.get(thread_id, 0) + 1
    _BG_SEQ[thread_id] = n
    return f"bg_{n}"


def _count_detached(thread_id: str) -> int:
    """Running DETACHED shells for a thread, the ``max_background`` cap.

    A run currently being awaited inline is registered but not detached, so it
    is excluded. Otherwise inline work would consume the background budget.
    """
    return sum(
        1
        for bg in _BG.get(thread_id, {}).values()
        if bg.running and getattr(bg, "detached", False)
    )


class ReattachedBackgroundShell:
    """A background shell recovered from a meta record after a ziro restart.

    It never spawned the process, so it has no ``Process`` and no pipe: output is
    read by **tailing the persisted files** from a per-stream offset, and liveness
    is a ``psutil`` check that also verifies the process is the SAME one (start-time
    match, the PID-reuse guard). ``read_shell``/``kill_shell`` treat it exactly
    like a live ``BackgroundShell`` (same ``read_new``/``close`` surface)."""

    # A recovered shell was detached by definition: it outlived the process that
    # spawned it. It is never awaited inline, so it needs no wait()/read_all().
    detached = True

    persist = True

    def __init__(self, record: dict, bg_dir: "Path"):
        self.command = record.get("command", "")
        self.pid = record.get("pid")
        self._identity = {
            "create_time": record.get("create_time"),
            "cmdline": record.get("cmdline"),
        }
        self._out_file = Path(record["out_file"]) if record.get("out_file") else None
        self._err_file = Path(record["err_file"]) if record.get("err_file") else None
        self._out_read = 0
        self._err_read = 0
        self._bg_dir = bg_dir
        self._handle = record["handle"]
        self._exit_code = record.get("exit_code")
        self._already_finished = record.get("status") == "finished"

    @property
    def running(self) -> bool:
        from ziro.tools.procinfo import is_alive

        if self._already_finished:
            return False
        return self.pid is not None and is_alive(self.pid, self._identity)

    async def read_new(self, max_bytes: int) -> tuple[str, str, bool, int | None]:
        more = False
        out_txt, self._out_read = _tail_file(self._out_file, self._out_read, max_bytes)
        err_txt, self._err_read = _tail_file(self._err_file, self._err_read, max_bytes)
        more = _has_more_bytes(self._out_file, self._out_read) or _has_more_bytes(
            self._err_file, self._err_read
        )
        out_s, _ = _cap_shell_output(out_txt, max_bytes)
        err_s, _ = _cap_shell_output(err_txt, max_bytes)
        if more:
            out_s += (
                f"\n[...more output pending: the delta is read in {max_bytes}-byte chunks]"
            )
        running = self.running
        code = None if running else self._exit_code
        return out_s, err_s, running, code

    def close(self) -> None:
        """Kill the process ONLY if it is still the same one (identity match) — never
        a reused PID — then drop the record."""
        from ziro.tools.procinfo import is_alive, kill_tree

        if self.pid is not None and is_alive(self.pid, self._identity):
            kill_tree(self.pid)
        from ziro.tools import bg_shell_store

        bg_shell_store.delete_record(self._bg_dir, self._handle)


def recover_bg_shells(
    thread_id: str, workspace: "Path | None" = None, ttl_hours: float | None = None
) -> int:
    """Rebuild ``_BG[thread_id]`` from the persisted meta records after a restart.

    A record still alive (and the SAME process — start-time match) is adopted as a
    ``ReattachedBackgroundShell``; an already-finished one is adopted read-only (so
    its result is still fetchable once); a dead or PID-reused one is finalized and
    its record deleted. When ``ttl_hours`` is given, a record older than the TTL that
    is NOT a live process is GC'd (a stale finished result, or a dead orphan). A
    live-but-expired process is left adoptable (never killed here). Returns the count
    adopted. Idempotent + non-fatal."""
    import time as _time

    from ziro.core.paths import resolve_scratch_dir
    from ziro.tools import bg_shell_store
    from ziro.tools.procinfo import is_alive

    bg_dir = resolve_scratch_dir(thread_id, workspace) / "bg"
    recs = bg_shell_store.read_records(bg_dir)
    adopted = 0
    now = _time.time()
    max_n = _BG_SEQ.get(thread_id, 0)
    for rec in recs:
        handle = rec.get("handle")
        if not handle:
            continue
        # Keep the sequence ahead of recovered handles so new spawns never collide.
        if handle.startswith("bg_"):
            try:
                max_n = max(max_n, int(handle[3:]))
            except ValueError:
                pass
        pid = rec.get("pid")
        ident = {"create_time": rec.get("create_time"), "cmdline": rec.get("cmdline")}
        finished = rec.get("status") == "finished"
        alive = (not finished) and pid is not None and is_alive(pid, ident)
        expired = (
            ttl_hours is not None
            and (now - float(rec.get("started_at") or now)) > ttl_hours * 3600
        )
        if alive:
            # A live process is adopted even past TTL (killing/forgetting live work is
            # worse than a slightly stale record).
            _BG.setdefault(thread_id, {})[handle] = ReattachedBackgroundShell(rec, bg_dir)
            adopted += 1
        elif finished and not expired:
            # Fresh finished result: keep it fetchable once.
            _BG.setdefault(thread_id, {})[handle] = ReattachedBackgroundShell(rec, bg_dir)
            adopted += 1
        else:
            # Dead, PID-reused, or expired → finalize + drop (also GC its files).
            bg_shell_store.delete_record(bg_dir, handle)
            for f in (rec.get("out_file"), rec.get("err_file")):
                try:
                    if f:
                        Path(f).unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
    _BG_SEQ[thread_id] = max_n
    return adopted


def list_background_shells(thread_id: str) -> list[dict]:
    """Snapshot of a thread's background shells for the ``/tasks`` view:
    ``[{handle, command, running, pid}]``. Includes shells reattached after a
    restart (durable bg)."""
    out: list[dict] = []
    for handle, bg in _BG.get(thread_id, {}).items():
        out.append({
            "handle": handle,
            "command": getattr(bg, "command", ""),
            "running": bool(getattr(bg, "running", False)),
            "pid": getattr(bg, "pid", None),
        })
    return out


def close_bash_session(thread_id: str) -> None:
    """Kill + drop the persistent bash session AND non-durable background shells for
    ``thread_id`` (thread switch / ``/clear`` / ``/reset``). A shell is LEFT RUNNING
    (dropped from the registry without killing) only when it is BOTH persist-marked
    AND actually detached (its meta record on disk lets the next process reattach;
    killing it would defeat durability). A persist-marked run that never detached is
    still an in-flight foreground command and must still be killed here, same as any
    other. No-op if none exists."""
    sess = _SESSIONS.pop(thread_id, None)
    if sess is not None:
        sess.close()
    for bg in _BG.pop(thread_id, {}).values():
        if not (getattr(bg, "persist", False) and getattr(bg, "detached", False)):
            bg.close()  # not a surviving durable run: kill on teardown as before
    _BG_SEQ.pop(thread_id, None)


def close_all_bash_sessions() -> None:
    """Kill every persistent bash session + NON-PERSIST background shell (process
    shutdown). Persist-marked bg shells are left running so a restart can reattach."""
    for sess in list(_SESSIONS.values()):
        sess.close()
    _SESSIONS.clear()
    for bucket in _BG.values():
        for bg in bucket.values():
            if not getattr(bg, "persist", False):
                bg.close()
    _BG.clear()
    _BG_SEQ.clear()


class ShellGate:
    """Pure decision object — no side effects. Built once from ``ShellConfig``."""

    def __init__(self, cfg: ShellConfig):
        self._cfg = cfg
        root = Path(cfg.workdir) if cfg.workdir else WORKSPACE_ROOT
        self._root = root.resolve()
        self._allow = [re.compile(p) for p in cfg.allow]
        self._deny = [re.compile(p) for p in cfg.effective_deny]

    @property
    def root(self) -> Path:
        return self._root

    def check(
        self,
        command: str,
        cwd: str | None,
        scratch_root: Path | str | None = None,
    ) -> GateDecision:
        cfg = self._cfg
        if not cfg.enabled:
            return GateDecision(allow=False, reason="shell disabled for this agent")
        if not command or not command.strip():
            return GateDecision(allow=False, reason="empty command")

        # 1) denylist backstop wins.
        for pat in self._deny:
            if pat.search(command):
                return GateDecision(
                    allow=False, reason=f"matched deny pattern: {pat.pattern}"
                )
        # 2) optional allowlist: empty ⇒ allow-all (gated by F06 + denylist).
        if self._allow and not any(p.search(command) for p in self._allow):
            return GateDecision(allow=False, reason="no allow pattern matched")

        # 3) parse to argv when no shell will interpret (sandbox / exec path).
        #    sandbox runs inside a Linux container → POSIX parsing regardless of
        #    host (so quotes are stripped correctly); host exec uses the host's
        #    convention.
        #    F27: only the host EXEC path (interpreter=host, use_shell=false)
        #    needs a parsed argv. interpreter=bash and mode=sandbox both hand the
        #    raw command to a bash that tokenizes it, so no pre-parse there.
        argv: list[str] = []
        if cfg.mode == "host" and cfg.interpreter == "host" and not cfg.use_shell:
            try:
                argv = split_command(command)
            except ValueError as exc:
                return GateDecision(allow=False, reason=f"unparseable command: {exc}")
            if not argv:
                return GateDecision(allow=False, reason="empty command")

        # 4) optional cwd confinement. A cwd under the workspace root OR the
        #    thread's scratch dir (Task 13: ``ZIRO_SCRATCH``) is accepted — the
        #    scratch dir is deliberately outside the workspace so scratch writes
        #    never land in the repo, but it is still a sanctioned, agent-owned
        #    location, so confine must not reject cwd there.
        target = (self._root / cwd).resolve() if cwd else self._root
        if cfg.confine:
            in_root = True
            try:
                target.relative_to(self._root)
            except ValueError:
                in_root = False
            in_scratch = False
            if not in_root and scratch_root is not None:
                try:
                    target.relative_to(Path(scratch_root).resolve())
                    in_scratch = True
                except ValueError:
                    in_scratch = False
            if not in_root and not in_scratch:
                return GateDecision(
                    allow=False,
                    reason=f"cwd escapes confinement root {self._root}",
                )
        if not target.exists():
            return GateDecision(allow=False, reason=f"cwd does not exist: {target}")

        return GateDecision(allow=True, resolved_cwd=str(target), argv=argv)


# The qualified name of the shell tool: the F06 permission globs are written
# against it (``shell:run_shell``).
SHELL_QNAME = "shell:run_shell"


def evaluate_shell_command(
    command: str,
    cfg: ShellConfig,
    *,
    cwd: str | None = None,
    scratch_root: Path | str | None = None,
    gate: ShellGate | None = None,
    permission_policy: "PermissionPolicy | None" = None,
    mode_spec: "ModeSpec | None" = None,
    mutating_globs: tuple[str, ...] = ("fs_write:*", "shell:*"),
) -> tuple[GateDecision, str]:
    """The verdict of the shell chain, exactly as ``run_shell`` sees it.

    The chain is the F06 permission verdict (deny / ask / allow) and then the
    ``ShellGate`` backstop (the non-removable ``DEFAULT_DENY``, the per-agent
    denylist, the optional allowlist and the cwd confinement). ``run_shell``
    itself is gated by F06 in the tool node (the ``pre_tool`` hook), so the
    permission part is optional here: a caller that has no policy (the tool
    node gates the call before it reaches the tool) passes none.

    Returns ``(decision, permission_action)``: the action is ``"allow"``,
    ``"ask"``, ``"deny"`` or ``"none"`` (no policy was consulted). A ``deny``
    verdict stops the chain: the command never reaches the gate.
    """
    action = "none"
    if permission_policy is not None:
        if mode_spec is not None:
            from ziro.permissions.mode import apply_mode

            pd = apply_mode(
                permission_policy, mode_spec, SHELL_QNAME, "local", set(), set(),
                tuple(mutating_globs),
            )
        else:
            from ziro.permissions.policy import evaluate

            pd = evaluate(permission_policy, SHELL_QNAME, "local", set(), set())
        action = pd.action
        if pd.action == "deny":
            return (
                GateDecision(
                    allow=False,
                    reason=f"the agent's permission policy denies it: {pd.reason}",
                ),
                action,
            )
    verdict = (gate or ShellGate(cfg)).check(command, cwd, scratch_root=scratch_root)
    return verdict, action


async def spawn_with_config(
    cfg: ShellConfig, command: str, *, root: Path, cwd: str | None, argv: list[str],
    env: dict, scratch: str = "", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    stdin=None, own_job: bool = False,
):
    """Start ``command`` the way ``cfg`` says: inside the sandbox launcher, through
    bash, through the host shell, or as a bare exec of ``argv``.

    The one spawn seam of the shell: ``run_shell`` and the plugin monitors both go
    through it, so a monitor can never run on the host when the agent's shell
    config sends its commands into a sandbox.

    ``own_job`` (Windows only) puts the process and everything it starts into a job object that dies with
    it (``kill_tree`` ends it): the stand-in for a POSIX process group, which reaches a child whose
    parent already died."""
    if own_job and os.name == "nt":
        proc = await _spawn_shell(cfg, command, root=root, cwd=cwd, argv=argv, env=env, scratch=scratch,
                                  stdout=stdout, stderr=stderr, stdin=stdin, suspended=True)
        from ziro.core import winjob

        winjob.adopt(proc.pid, resume=True, handle=winjob.process_handle(proc))
        return proc
    return await _spawn_shell(cfg, command, root=root, cwd=cwd, argv=argv, env=env, scratch=scratch,
                              stdout=stdout, stderr=stderr, stdin=stdin)


async def _ready_sandbox(
    cfg: ShellConfig, root: Path, scratch: str, env: dict
) -> tuple[SandboxBackend, SandboxPolicy, str]:
    """The backend ``cfg`` names, its policy and scratch path, checked and ready to wrap a
    command. Raises ``SandboxUnavailable``."""
    backend = resolve_backend(cfg)
    policy = SandboxPolicy()
    sandbox_scratch = scratch
    if backend.applies_policy:
        # A command with no thread has no scratch dir: it gets this
        # process's private one, never an empty path (which resolves to the
        # command's cwd and would become a write root). The template backend
        # keeps the raw value, byte-identical to before F53: its launcher
        # alone decides what ``{scratch}`` means ("" without a thread).
        try:
            scratch_path = Path(scratch) if scratch else process_scratch()
            sandbox_scratch = str(scratch_path)
            policy = build_policy(
                cfg.sandbox,
                root=root,
                scratch=scratch_path,
                data_dir=resolve_workspace_data_dir(),
                user_root=resolve_user_root(),
                home=Path.home(),
            )
        except (OSError, RuntimeError) as exc:
            # Still fail closed, with the sandbox text rather than a generic error.
            # Python < 3.13 raises RuntimeError for a symlink loop in Path.resolve().
            raise SandboxUnavailable(
                "cannot prepare the sandbox policy: "
                f"{getattr(exc, 'strerror', None) or exc}"
            ) from exc
    availability = await backend.ready(
        policy, root=root, scratch=sandbox_scratch, env=env
    )
    if not availability.ok:
        raise SandboxUnavailable(availability.reason)
    return backend, policy, sandbox_scratch


def sandbox_usable(cfg: ShellConfig, scratch: Path | None) -> bool:
    """Whether one call can run in ``cfg``'s sandbox right now (its mode aside), by the check
    the spawn itself makes. Blocking; it uses a thread of its own, since the caller's may run an event loop."""
    from concurrent.futures import ThreadPoolExecutor

    try:
        if scratch is not None:
            scratch.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(1) as pool:
            pool.submit(lambda: asyncio.run(_ready_sandbox(
                cfg, ShellGate(cfg).root, str(scratch) if scratch else "", _scrub_env(cfg.env_passthrough)))).result()
    except SandboxUnavailable as exc:
        logger.debug("no sandbox for this command: {}", exc.reason)
        return False
    except Exception as exc:  # noqa: BLE001 - a sandbox that cannot be checked is not usable
        logger.debug("the sandbox could not be checked: {}", type(exc).__name__)
        return False
    return True


async def _spawn_shell(
    cfg: ShellConfig, command: str, *, root: Path, cwd: str | None, argv: list[str],
    env: dict, scratch: str = "", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    stdin=None, suspended: bool = False,
):
    kwargs: dict = dict(cwd=cwd, env=env, stdout=stdout, stderr=stderr)
    if stdin is not None:
        kwargs["stdin"] = stdin
    if os.name != "nt":
        kwargs["start_new_session"] = True  # own process group → killpg
    else:
        kwargs["creationflags"] = 0x00000200 | (0x00000004 if suspended else 0)  # NEW_PROCESS_GROUP [+ SUSPENDED]

    if cfg.mode == "sandbox":
        # F53: the backend owns the wrapper, and every spawn path ends here, so a
        # command in sandbox mode can never fall back to the host. An unavailable
        # backend (or a policy it refuses) raises and nothing is spawned.
        backend, policy, sandbox_scratch = await _ready_sandbox(cfg, root, scratch, env)
        wrapped = backend.wrap(
            # F27: run a real bash INSIDE the sandbox so pipes/redirects/heredocs
            # are interpreted (the argv is not split again, so shell features stay).
            ["bash", "-lc", command],
            policy,
            root=root,
            cwd=cwd,
            scratch=sandbox_scratch,
            env=env,
        )
        kwargs["env"] = wrapped.env
        return await asyncio.create_subprocess_exec(*wrapped.argv, **kwargs)
    if cfg.interpreter == "bash":
        # F27: hand the command verbatim to bash (Git Bash / WSL on Windows) so
        # quoting + heredocs behave identically on every OS.
        return await asyncio.create_subprocess_exec(
            *_resolve_bash(cfg), bash_arg(_plugin_path_command(cfg, env, command)), **kwargs
        )
    # interpreter == "host": legacy host default shell (cmd.exe / /bin/sh).
    if cfg.use_shell:
        return await asyncio.create_subprocess_shell(
            _plugin_path_command(cfg, env, command),
            executable=cfg.shell_executable,
            **kwargs,
        )
    return await asyncio.create_subprocess_exec(*argv, **kwargs)


def make_shell_tool(cfg: ShellConfig):
    """Build the async ``run_shell`` deferred tool bound to ``cfg``."""
    gate = ShellGate(cfg)

    async def _spawn(
        cfg: ShellConfig, command: str, decision: GateDecision, env: dict, scratch: str = "",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    ):
        # Durable bg: a detached run_shell call passes open FILE objects as stdout/
        # stderr so the child writes to disk directly (inherited fds). It then
        # survives our death (a PIPE child would get SIGPIPE on its next write
        # once our read end closes).
        return await spawn_with_config(
            cfg, command, root=gate.root, cwd=decision.resolved_cwd, argv=decision.argv,
            env=env, scratch=scratch, stdout=stdout, stderr=stderr,
        )

    def _prep(
        cfg: ShellConfig, config: RunnableConfig, command: str, cwd: str | None, bins: list[str] | None = None
    ) -> tuple[GateDecision | None, dict, Path | None, str | None]:
        """Shared gate + env + scratch resolution for every shell entry point.

        Returns ``(decision, env, scratch_dir, error)``: on a gate block, ``error``
        is the ``[blocked: …]`` string and the rest are None; otherwise ``error`` is
        None. Scratch is resolved BEFORE the gate so ``ShellGate.confine`` can accept
        a ``cwd`` under the thread's scratch dir; absent a thread_id it stays None."""
        configurable = config.get("configurable") or {}
        tid = configurable.get("thread_id")
        ws = configurable.get("workspace")
        scratch_dir: Path | None = None
        if tid:
            scratch_dir = resolve_scratch_dir(tid, Path(ws) if ws else None)
            scratch_dir.mkdir(parents=True, exist_ok=True)

        decision, _action = evaluate_shell_command(
            command, cfg, cwd=cwd, scratch_root=scratch_dir, gate=gate
        )
        if not decision.allow:
            logger.warning(
                "run_shell blocked: {} | command={!r}", decision.reason, command
            )
            return None, {}, None, f"[blocked: {decision.reason}]"

        env = _scrub_env(cfg.env_passthrough)
        if cfg.secrets:  # F57 item 8: only what the agent's config grants by name
            from ziro.redact import add_names
            from ziro.secrets import get_secret

            add_names(cfg.secrets)

            env.update({n: v for n in cfg.secrets if (v := get_secret(n))})
        # F27: deterministic UTF-8 in the child so output encoding does not vary by
        # host locale (and Windows tools stop emitting cp1252).
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        if os.name != "nt":
            env.setdefault("LC_ALL", "C.UTF-8")
        if scratch_dir is not None:
            env["ZIRO_SCRATCH"] = str(scratch_dir)
        # The way back from scratch. Seen live: agents cd into $ZIRO_SCRATCH to
        # run a scratch script, then guess the project with $OLDPWD or ../..
        # and write the deliverable into scratch (or into Git's install dir).
        env["ZIRO_PROJECT_ROOT"] = str(gate.root)
        npm_root = None if cfg.mode == "sandbox" else _npm_global_root()
        if npm_root:
            env["NODE_PATH"] = os.pathsep.join(
                p for p in (env.get("NODE_PATH"), npm_root) if p
            )
        # D53: a trusted, active plugin's bin/ goes AFTER the user's entries, so a
        # plugin cannot shadow a system command. The dirs travel in their own env
        # var and the COMMAND appends them to the PATH the shell really has (a
        # login profile may replace the inherited PATH, which would drop them).
        # Host paths do not exist inside a sandbox, so sandbox mode never gets them.
        if cfg.mode != "sandbox":
            from ziro.plugins.extras import plugin_bin_dirs

            if bins is None:
                bins = plugin_bin_dirs(configurable)
            if bins:
                env[PLUGIN_BIN_ENV] = os.pathsep.join(bins)
                if not _path_export(cfg):
                    # No shell to run the PATH export (cmd.exe, or a direct exec):
                    # the environment carries the dirs, appended to the user's PATH.
                    base_path = env.get("PATH")
                    if base_path:
                        env["PATH"] = os.pathsep.join([base_path, *bins])
                    else:
                        # PATH is not in env_passthrough: leave PATH unset so the
                        # OS default still applies. The plugin dirs must never
                        # become the ONLY PATH the child has.
                        logger.debug(
                            "the plugin bin/ dirs are not on the PATH: this call "
                            "runs no shell and PATH is not in env_passthrough"
                        )
        return decision, env, scratch_dir, None

    async def _register(
        cfg: ShellConfig, command: str, decision: GateDecision, env: dict, scratch: "Path | None",
        thread_id: str,
    ) -> tuple["BackgroundShell | None", str, str | None]:
        """Spawn and register a run. Every run goes through here, detached or not,
        which is what makes read/kill/escalation work for all of them.

        Returns ``(shell, handle, error)``; on spawn failure ``error`` is the
        ``[error: ...]`` string and ``shell`` is None.
        """
        handle = _next_bg_handle(thread_id)
        from ziro.core.resources import bg_shell_persist

        persist = bg_shell_persist(cfg) and scratch is not None
        out_file = err_file = bg_dir = None
        out_fh = err_fh = None
        spawn_err: str | None = None
        if persist:
            assert scratch is not None  # persist implies scratch is not None
            bg_dir = Path(scratch) / "bg"
            bg_dir.mkdir(parents=True, exist_ok=True)
            out_file = bg_dir / f"{handle}.out"
            err_file = bg_dir / f"{handle}.err"
            out_fh = open(out_file, "ab")
            err_fh = open(err_file, "ab")
        try:
            proc = await _spawn(
                cfg, command, decision, env, scratch=str(scratch) if scratch else "",
                stdout=out_fh or asyncio.subprocess.PIPE,
                stderr=err_fh or asyncio.subprocess.PIPE,
            )
        except SandboxUnavailable as exc:
            # Fail closed (F53): the command did not run and never falls back to
            # the host. The reason is the one-line account; the text is exact.
            logger.warning("run_shell sandbox unavailable: {}", exc.reason)
            spawn_err = unavailable_message(exc.reason)
        except Exception as exc:  # spawn failure (bad executable, OS error, ...)
            logger.warning("run_shell spawn error: {}", exc)
            spawn_err = f"[error: {exc}]"
        finally:
            # The child inherited its own fds; drop our copies so we do not pin them.
            for fh in (out_fh, err_fh):
                if fh is not None:
                    try:
                        fh.close()
                    except Exception:  # noqa: BLE001
                        pass
        if spawn_err is not None:
            # Nothing ran, so the empty output files have no record to find them.
            for f in (out_file, err_file):
                if f is not None:
                    try:
                        remove_file(f)
                    except OSError:
                        pass
            return None, handle, spawn_err
        meta = None
        if persist:
            import time

            from ziro.tools.procinfo import proc_identity

            ident = proc_identity(proc.pid) or {}
            meta = {
                "handle": handle,
                "pid": proc.pid,
                "create_time": ident.get("create_time"),
                "cmdline": ident.get("cmdline"),
                "command": command,
                "cwd": decision.resolved_cwd,
                "out_file": str(out_file),
                "err_file": str(err_file),
                "started_at": time.time(),
                "status": "running",
                "exit_code": None,
            }
        # ponytail: per-stream buffer ceiling = 10x the sync cap; a runaway producer
        # keeps the first N bytes and drops the rest (noted on read), never OOMs.
        bg = BackgroundShell(
            proc, command, cap=cfg.max_output_bytes * 10,
            out_file=out_file, err_file=err_file, meta=meta, bg_dir=bg_dir,
        )
        _BG.setdefault(thread_id, {})[handle] = bg
        return bg, handle, None

    def _purge_persist_files(bg: "BackgroundShell") -> None:
        """Unlink a persist-marked run's ``.out``/``.err`` files, best-effort.
        No-op when the run was never persist-marked (both files are None)."""
        for f in (bg.out_file, bg.err_file):
            if f is not None:
                try:
                    remove_file(f)
                except Exception:  # noqa: BLE001
                    pass

    def _handle_notice(handle: str, prefix: str) -> str:
        return (
            f"{prefix}\nWait for it with read_shell({handle!r}, wait_s=300) (do not "
            f"sleep in run_shell); stop it with kill_shell({handle!r})."
        )

    @tool
    async def run_shell(
        command: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
        background: bool = False,
        cwd: str | None = None,
    ) -> str:
        """Run a shell command on the host (or in the configured sandbox). Gated by
        the permission system, so most calls require human approval. Use for local
        inspection, builds, tests, and scripted tasks. ``cwd`` is optional and
        resolves against the project root.

        Commands start in the project root (``$ZIRO_PROJECT_ROOT``); this thread's
        throwaway scratch dir (``tmp://``) is ``$ZIRO_SCRATCH``. Run a scratch
        script BY PATH from the project root, e.g. ``python "$ZIRO_SCRATCH/build.py"``,
        and do not ``cd "$ZIRO_SCRATCH"``: relative paths the script writes then
        land in the project, where deliverables belong. Under bash (the default,
        also on Windows) discard output with ``/dev/null``: ``2>nul`` is a cmd.exe
        idiom that bash turns into a stray file named ``nul``. ``NODE_PATH``
        includes the global npm root, so a scratch script can ``require`` a
        package installed with ``npm install -g``.

        Set ``background=True`` for a long-running command (dev server, watcher)
        you want to poll rather than block on: it returns a handle at once, and you
        read it with ``read_shell(handle)`` or stop it with ``kill_shell(handle)``.
        A command run in the foreground that outlives the configured timeout is not
        killed; it keeps running and you get its handle back instead.

        Note: this agent's shell policy may force foreground or background
        regardless of what you pass here.
        """
        # Command rules may send one call into the sandbox: a copy, the shared config stays as it is.
        call_cfg = cfg
        if (config.get("configurable") or {}).get(FORCE_SANDBOX_KEY):
            call_cfg = cfg.model_copy(update={"mode": "sandbox"})
        bins: list[str] | None = None
        if call_cfg.mode != "sandbox":
            # First call shells out to npm; keep it off the event loop. _prep then
            # reads the cached value.
            await asyncio.to_thread(_npm_global_root)
            # The plugin bin/ set walks every trusted plugin tree (a signature each): off the loop too.
            from ziro.plugins.extras import plugin_bin_dirs

            bins = await asyncio.to_thread(plugin_bin_dirs, config.get("configurable") or {})
        decision, env, scratch_dir, err = _prep(call_cfg, config, command, cwd, bins)
        if err is not None:
            return err
        assert decision is not None
        configurable = config.get("configurable") or {}
        thread_id = configurable.get("thread_id") or "_default"
        # Headless has no event loop after turn end, so an escalated run would
        # have nothing to poll it: a headless foreground run over timeout_s is
        # killed, not escalated, same as before this tool collapsed. This does
        # NOT gate an explicit background=True detach, which is fine headless
        # too (see AGENTS.md Background execution section).
        interactive = bool(configurable.get("interactive"))
        detach = resolve_background(cfg.background, background)

        # F27 Phase 4: persistent-session path (bash host mode only). One bash per
        # thread_id keeps cd/venv/env across calls. A shared session has no
        # individual process to hand off, so it cannot register-at-birth and never
        # escalates; a detaching run falls through to the oneshot path below.
        if (
            not detach
            and cfg.session == "persistent"
            and cfg.interpreter == "bash"
            and call_cfg.mode == "host"
        ):
            sess = _SESSIONS.get(thread_id)
            if sess is not None and not sess.matches(env):
                # The plugin bin/ set (or the inherited PATH) changed; a live bash
                # keeps the PATH it was spawned with. ponytail: the fresh session
                # drops cd/exports; an in-session `export PATH=` would keep them but
                # fights venvs.
                sess.close()
                _SESSIONS.pop(thread_id, None)
                sess = None
            if sess is None:
                try:
                    sess = PersistentBashSession(
                        _resolve_bash(cfg), decision.resolved_cwd, env, cfg.timeout_s
                    )
                except Exception as exc:  # no bash located
                    logger.warning("run_shell persistent spawn error: {}", exc)
                    return f"[error: {exc}]"
                _SESSIONS[thread_id] = sess
            # Only pass an explicit per-call cwd (None means stay where the session
            # is, so a prior `cd` persists, which is the point of the session).
            try:
                out_raw, code = await sess.run(command, cwd)
            except asyncio.TimeoutError:
                sess.close()
                _SESSIONS.pop(thread_id, None)
                return f"[timeout: command exceeded {cfg.timeout_s:g}s and was killed]"
            except Exception as exc:  # session died mid-command, drop it and report
                logger.warning("run_shell persistent session error: {}", exc)
                sess.close()
                _SESSIONS.pop(thread_id, None)
                return f"[error: {exc}]"
            out_txt = out_raw.replace("\r\n", "\n")
            out_s, _ = _cap_shell_output(out_txt, cfg.max_output_bytes)
            parts = [f"exit_code={code}"]
            if out_s.strip():
                parts.append(f"output:\n{out_s}")  # stdout+stderr merged in this mode
            return "\n".join(parts)

        if detach and _count_detached(thread_id) >= cfg.max_background:
            return (
                f"[background cap reached: {cfg.max_background} concurrent background "
                f"shells; wait for one to finish or kill_shell one]"
            )

        bg, handle, spawn_err = await _register(
            call_cfg, command, decision, env, scratch_dir, thread_id
        )
        if spawn_err is not None:
            return spawn_err
        assert bg is not None

        if detach:
            bg.detached = True
            return _handle_notice(
                handle, f"Started background command as {handle!r} (still running)."
            )

        def _drop_and_kill() -> None:
            _BG.get(thread_id, {}).pop(handle, None)
            bg.close()
            # close() cancels the waiter, so _persist_exit deletes the meta
            # record, but the .out/.err files are only unlinked on the success
            # path below. Purge them here too so a `never` timeout, a cap-full
            # escalation, or a cancelled inline wait does not leave orphan
            # files with no record, invisible to the record-driven TTL GC.
            _purge_persist_files(bg)

        try:
            await asyncio.wait_for(bg.wait(), cfg.timeout_s)
        except asyncio.TimeoutError:
            if not interactive or cfg.background == "never":
                _drop_and_kill()
                return f"[timeout: command exceeded {cfg.timeout_s:g}s and was killed]"
            if _count_detached(thread_id) >= cfg.max_background:
                _drop_and_kill()
                return (
                    f"[timeout: exceeded {cfg.timeout_s:g}s; background is full "
                    f"({cfg.max_background}/{cfg.max_background}), so the command was "
                    f"killed. Kill one with kill_shell(<handle>) and retry.]"
                )
            bg.detached = True
            return _handle_notice(
                handle,
                f"[timeout: exceeded {cfg.timeout_s:g}s; still running as {handle!r}.]",
            )
        except asyncio.CancelledError:
            # The turn itself was cancelled while awaiting inline. bg.wait()
            # shields the process wait, so it keeps running; without this the
            # _BG entry would strand forever with detached=False, never
            # tripping the cap and never leaving the registry. Unlike a
            # subagent task, a shell run holds a real process, so reclaiming
            # always means killing it, not just dropping the handle.
            _drop_and_kill()
            raise

        out_s, err_s = await bg.read_all(cfg.max_output_bytes)
        _BG.get(thread_id, {}).pop(handle, None)
        if bg.persist:
            # This run never detached, so durability never applied to it: only a
            # run that actually detached is meant to leave a reattachable trace.
            from ziro.tools import bg_shell_store

            assert bg._bg_dir is not None  # persist implies _bg_dir was set
            bg_shell_store.delete_record(bg._bg_dir, handle)
            _purge_persist_files(bg)
        parts = [f"exit_code={bg.exit_code}"]
        if out_s.strip():
            parts.append(f"stdout:\n{out_s}")
        if err_s.strip():
            parts.append(f"stderr:\n{err_s}")
        return "\n".join(parts)

    @tool
    async def read_shell(
        handle: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
        wait_s: float = 0,
    ) -> str:
        """Read output produced by a running command SINCE THE LAST read (or since
        it started, on the first read). Returns its running/finished status and,
        once finished, its exit code. Pass wait_s (seconds, up to
        ``MAX_READ_WAIT_S``) to block until the command finishes or the wait runs
        out, instead of polling or sleeping in run_shell."""
        tid = (config.get("configurable") or {}).get("thread_id") or "_default"
        bg = _BG.get(tid, {}).get(handle)
        if bg is None:
            return f"[no such shell: {handle!r}]"
        if wait_s > 0:
            await _wait_finished(bg, min(float(wait_s), MAX_READ_WAIT_S))
        out_s, err_s, running, code = await bg.read_new(cfg.max_output_bytes)
        status = "running" if running else f"finished (exit_code={code})"
        parts = [f"status: {status}"]
        if out_s.strip():
            parts.append(f"stdout:\n{out_s}")
        if err_s.strip():
            parts.append(f"stderr:\n{err_s}")
        if not out_s.strip() and not err_s.strip():
            parts.append("(no new output)")
        return "\n".join(parts)

    @tool
    async def kill_shell(
        handle: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
    ) -> str:
        """Kill a running command (and its child processes) and drop its handle."""
        tid = (config.get("configurable") or {}).get("thread_id") or "_default"
        bg = _BG.get(tid, {}).pop(handle, None)
        if bg is None:
            return f"[no such shell: {handle!r}]"
        bg.close()
        return f"Killed background command {handle!r}."

    if cfg.secrets:  # F57 item 8: the approval prompt names what the command will receive
        run_shell.metadata = {**(run_shell.metadata or {}), "granted_secrets": list(cfg.secrets)}
    return [run_shell, read_shell, kill_shell]
