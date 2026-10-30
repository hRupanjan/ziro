"""Hermetic PTY harness: launch the REAL ziro against a scripted model, key-less and offline.

Nothing here reads a `.env` file or the parent environment's values: the child env is BUILT from
a small allowlist (`Sandbox.env`). See README.md for what is faked and how.

Three ways to run the binary, all sharing one `Sandbox` (throwaway HOME, ZIRO_HOME, workspace,
fake `bin/`, scripted model, unique process token):

* `Sandbox.run(...)`   pipes, stdout and stderr kept apart (`-p`, `--json`, `ziro plugin ...`)
* `Sandbox.repl(...)`  a PTY driven by `PtyProc` (the rich REPL, `--no-tui`)
* `Sandbox.tui(...)`   the Textual TUI under tui-test (`Tui`)

`Sandbox.reap()` ends every process that carries the sandbox token (or lives in its tmp tree) and
reports the survivors, so a test fails when a descendant outlives the session.
"""
from __future__ import annotations

import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil
import pytest

if sys.platform != "win32":  # the PTY runner is POSIX-only; the module stays importable elsewhere (fixture unit tests)
    import pty

from tests.e2e.hermetic.scripted_model import ScriptedModel

REPO = Path(__file__).resolve().parents[3]
MODEL_ID = "scripted-1"
# Generous: the suite also runs under `-n 4` next to ~5000 other tests. Every wait polls
# against a deadline and returns the moment its condition holds, so a large ceiling costs nothing.
CALL_TIMEOUT_S = 90.0
EXIT_TIMEOUT_S = 40.0

# Probes the product makes on a cold cache and survives when refused: the trap refuses them and the
# test does not fail on them. tiktoken fetching its BPE file (the heuristic counter takes over) is
# avoided anyway when the machine has a tiktoken cache to seed from (`Sandbox.seed`).
KNOWN_REFUSED_HOSTS = ("openaipublic.blob.core.windows.net",)

requires_tui_test = pytest.mark.skipif(
    shutil.which("tui-test") is None, reason="tui-test CLI not on PATH (hermetic TUI tests need it)")
requires_ziro_bin = pytest.mark.skipif(
    not os.getenv("ZIRO_E2E_BIN") and shutil.which("uv") is None,
    reason="uv not on PATH (the default binary under test is this checkout via `uv run`)")


def ziro_argv() -> list[str]:
    """The ziro under test; same contract as `tests/e2e/harness.py::ziro_cmd` (not imported: that
    module reads the repo `.env` at import). Default: this checkout, offline and frozen so `uv run`
    never resolves or downloads anything."""
    choice = os.getenv("ZIRO_E2E_BIN", "")
    if not choice:
        return ["uv", "run", "--frozen", "--offline", "--project", str(REPO), "ziro"]
    if choice == "installed":
        found = shutil.which("ziro")
        assert found, "ZIRO_E2E_BIN=installed but no `ziro` on PATH"
        return [found]
    return [choice]


def _uv_cache_dir() -> str | None:
    """Where uv keeps its cache, so a throwaway HOME does not make `uv run` rebuild it."""
    if os.getenv("UV_CACHE_DIR"):
        return os.environ["UV_CACHE_DIR"]
    cache = Path.home() / ".cache" / "uv"
    return str(cache) if cache.is_dir() else None


@dataclass
class Result:
    """A finished child: stdout and stderr kept apart."""

    argv: list[str]
    returncode: int
    stdout: str
    stderr: str

    def json(self) -> Any:
        return json.loads(self.stdout)


@dataclass
class Sandbox:
    """Everything one test owns: dirs, a scripted model, the child env, the processes it spawned."""

    root: Path
    model: ScriptedModel
    token: str = field(default_factory=lambda: uuid.uuid4().hex)
    extra_env: dict[str, str] = field(default_factory=dict)
    path_prepend: list[Path] = field(default_factory=list)
    _procs: list[Any] = field(default_factory=list)
    _tuis: list[Tui] = field(default_factory=list)

    # ---- layout ---------------------------------------------------------------------------
    def __post_init__(self) -> None:
        self.home = self.root / "home"           # HOME / USERPROFILE: the fake user's home
        self.ziro_home = self.root / "ziro-home"
        self.ws = self.root / "ws"
        self.bindir = self.root / "bin"          # fake npm / bun and friends
        self.tmp = self.root / "tmp"
        for d in (self.home, self.ziro_home, self.ws, self.bindir, self.tmp):
            d.mkdir(parents=True, exist_ok=True)
        self.path_prepend.insert(0, self.bindir)
        self.seed()

    @property
    def claude_home(self) -> Path:
        return self.home / ".claude"

    def seed(self) -> None:
        """Files that point the bundled `default` agent at the scripted model and keep every
        catalog and bundled MCP server off the network (see README.md)."""
        self.settings: dict[str, Any] = {"meta": {"provider": "openai", "model": MODEL_ID},
                                         "mcp": {"servers": {"deepwiki": {"enabled": False}}}}
        self.write_settings()
        # tiktoken downloads its BPE file into <TMPDIR>/data-gym-cache on first use; seed a private cache
        # from the machine's one (a public vocabulary file) so the throwaway TMPDIR does not mean a download.
        cache = self.root / "tiktoken-cache"
        cache.mkdir(exist_ok=True)
        machine = Path(os.getenv("TIKTOKEN_CACHE_DIR") or Path(tempfile.gettempdir()) / "data-gym-cache")
        if machine.is_dir():
            for f in machine.iterdir():
                if f.is_file() and not (cache / f.name).exists():
                    (cache / f.name).symlink_to(f)   # a link, not a copy: the file is 5 MB and every test would pay it
        # Fresh (24 h TTL) catalog caches: the live fetch is then never attempted.
        (self.ziro_home / "openai_model_catalog.json").write_text(json.dumps([MODEL_ID]), encoding="utf-8")
        (self.ziro_home / "model_catalog.json").write_text(json.dumps({MODEL_ID: {
            "id": MODEL_ID, "context_length": 128000, "max_completion_tokens": 8192,
            "supported_parameters": ["temperature", "tools"], "input_modalities": ["text"],
            "provider": "scripted"}}), encoding="utf-8")

    def write_settings(self) -> None:
        """Write the user-layer override of the bundled `default` agent (it deep-merges over the shipped one)."""
        import yaml
        agent = self.ziro_home / "agents" / "default"
        agent.mkdir(parents=True, exist_ok=True)
        (agent / "settings.yaml").write_text(yaml.safe_dump(self.settings), encoding="utf-8")

    def set_setting(self, section: str, **values: Any) -> None:
        """Merge `values` into a section of that override (set it before the first launch)."""
        self.settings.setdefault(section, {}).update(values)
        self.write_settings()

    def allow_children(self, *agent_ids: str) -> None:
        """Let the `default` agent spawn these (plugin) agents too; its shipped allowlist is read-only natives."""
        natives = ("scout", "fact_checker", "reflector", "reviewer", "summarizer")
        self.set_setting("subagents", allowed_children=[*natives, *agent_ids])

    @property
    def keyring_file(self) -> Path:
        return self.root / "keyring.json"

    def use_fake_keyring(self) -> None:
        """Swap the failing keyring for the file-backed one (`fake_keyring/`): the product then treats it as
        an OS credential store, and `keyring_items()` shows what it holds."""
        self.extra_env.update({
            "PYTHON_KEYRING_BACKEND": "hermetic_keyring.Keyring",
            "HERMETIC_KEYRING_FILE": str(self.keyring_file),
            "PYTHONPATH": str(Path(__file__).resolve().parent / "fake_keyring")})

    def keyring_items(self) -> dict[str, str]:
        try:
            return json.loads(self.keyring_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    # ---- environment ----------------------------------------------------------------------
    def env(self, **extra: str) -> dict[str, str]:
        """The child environment: an allowlist, never a copy of ours."""
        keep = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "COLORTERM", "SHELL")
        env = {k: os.environ[k] for k in keep if k in os.environ}
        env["PATH"] = os.pathsep.join([*map(str, self.path_prepend), env.get("PATH", os.defpath)])
        env.setdefault("LANG", "C.UTF-8")
        env.setdefault("TERM", "xterm-256color")
        cache = _uv_cache_dir()
        if cache:
            env["UV_CACHE_DIR"] = cache
        model = self.model
        env.update({
            "HOME": str(self.home), "USERPROFILE": str(self.home), "TMPDIR": str(self.tmp),
            "CLAUDE_CONFIG_DIR": str(self.claude_home),
            "TIKTOKEN_CACHE_DIR": str(self.root / "tiktoken-cache"),
            "ZIRO_HOME": str(self.ziro_home), "ZIRO_WORKSPACE": str(self.ws),
            # the workspace is a tmp dir we created; without this the folder-trust prompt blocks the composer
            "ZIRO_TRUST_ALL": "1",
            "ZIRO_NO_UPDATE_CHECK": "1", "ZIRO_PLUGIN_PREFER_HTTPS": "1",
            "ZIRO_DISABLE_PLUGIN_AUTOUPDATE": "1",
            "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
            "UV_FROZEN": "1", "UV_OFFLINE": "1", "NO_COLOR": "1",
            # a spawned child agent builds a graph that would fetch an HF model on a cold cache: say "offline"
            # instead of making the trap refuse a CONNECT
            "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
            # the scripted model, through the built-in `openai` provider
            "ZIRO_LLM_PROVIDER": "openai", "OPENAI_API_KEY": "scripted-not-a-key",
            "OPENAI_BASE_URL": model.base_url, "OPENAI_MODEL": model.model,
            # `-p` insists on this key whatever the provider; the value is a placeholder, never used
            "OPENROUTER_API_KEY": "unused",
            # the network trap: anything that would leave the machine lands on the scripted server
            "HTTP_PROXY": model.proxy_url, "HTTPS_PROXY": model.proxy_url,
            "http_proxy": model.proxy_url, "https_proxy": model.proxy_url,
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
            # lets reap() find a descendant that daemonised away from our process tree
            "ZIRO_E2E_TOKEN": self.token,
        })
        for tier in ("PLANNING", "EXECUTION", "FAST_EXECUTION"):
            env[f"OPENAI_{tier}_MODEL"] = model.model
        env.update(self.extra_env)
        env.update(extra)
        return env

    def chat_args(self, thread: str | None = None) -> list[str]:
        """`--user` pre-resolves the setup wizard; `--flavour chat` skips the flavour picker."""
        args = ["--user", "e2e", "--flavour", "chat", "--agent", "default"]
        return [*args, "--thread", thread] if thread else args

    # ---- runners --------------------------------------------------------------------------
    def run(self, *args: str, stdin: str | None = None, timeout: float = CALL_TIMEOUT_S,
            env: dict[str, str] | None = None) -> Result:
        """`ziro <args>` with stdout and stderr captured separately (no TTY). The child leads its own
        process group, which is killed on a timeout."""
        argv = [*ziro_argv(), *args]
        proc = subprocess.Popen(
            argv, cwd=self.ws, env=env if env is not None else self.env(), text=True,
            encoding="utf-8", errors="replace", start_new_session=True,
            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self._procs.append(proc)
        try:
            out, err = proc.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            _killpg(proc.pid)
            out, err = proc.communicate()
            raise AssertionError(f"timed out after {timeout}s: {' '.join(args)}\n"
                                 + self.diagnostics(f"stdout:\n{out}\nstderr:\n{err[-3000:]}")) from None
        _killpg(proc.pid)  # anything the run left behind in its group
        return Result(argv, proc.returncode, out, err)

    def pty(self, *args: str, env: dict[str, str] | None = None) -> PtyProc:
        """`ziro <args>` on a PTY (a prompt that needs a terminal, a signal sent to a live session)."""
        p = PtyProc([*ziro_argv(), *args], cwd=self.ws, env=env if env is not None else self.env(), sandbox=self)
        self._procs.append(p)
        return p

    def repl(self, *args: str, thread: str | None = None) -> PtyProc:
        """The rich REPL on a PTY (`--no-tui`)."""
        return self.pty(*self.chat_args(thread or f"e2e-{uuid.uuid4().hex[:8]}"), "--no-tui", *args)

    def tui(self, *args: str, thread: str | None = None, cols: int = 120, rows: int = 40) -> Tui:
        """The Textual TUI under tui-test (started; the composer is drawn when this returns)."""
        t = Tui(self, [*self.chat_args(thread or f"e2e-{uuid.uuid4().hex[:8]}"), *args], cols, rows)
        self._tuis.append(t)
        t.start()
        return t

    # ---- processes ------------------------------------------------------------------------
    def leftovers(self) -> list[psutil.Process]:
        """Live processes that belong to this sandbox: they carry its token in their environment, or
        run with a cwd or a command line inside its tmp tree. (A process we cannot inspect is skipped.)"""
        root = str(self.root)
        found: list[psutil.Process] = []
        me = os.getpid()
        for p in psutil.process_iter():
            if p.pid == me:
                continue
            try:
                if p.status() == psutil.STATUS_ZOMBIE:
                    continue
                if p.environ().get("ZIRO_E2E_TOKEN") == self.token:
                    found.append(p)
                elif root in " ".join(p.cmdline()) or p.cwd().startswith(root):
                    found.append(p)
            except (psutil.NoSuchProcess, psutil.AccessDenied, ProcessLookupError, OSError):
                continue
        return found

    def reap(self, grace_s: float = 10.0) -> list[str]:
        """Close the TUIs, wait up to `grace_s` for the sandbox's processes to exit on their own, then
        kill what is left. Returns a description of every process that did NOT exit by itself."""
        for t in self._tuis:
            t.close()
        deadline = time.monotonic() + grace_s
        survivors = self.leftovers()
        while survivors and time.monotonic() < deadline:
            time.sleep(0.05)
            survivors = self.leftovers()
        described = [f"pid {p.pid} {' '.join(_safe_cmdline(p))[:160]}" for p in survivors]
        for p in survivors:
            _kill_tree(p)
        for pr in self._procs:
            if isinstance(pr, PtyProc):
                pr.close()
        return described

    def diagnostics(self, extra: str = "") -> str:
        parts = [extra] if extra else []
        parts.append(self.model.dump())
        return "\n".join(parts)


def _safe_cmdline(p: psutil.Process) -> list[str]:
    try:
        return p.cmdline()
    except (psutil.Error, OSError):
        return ["?"]


def _kill_tree(p: psutil.Process) -> None:
    try:
        procs = [*p.children(recursive=True), p]
    except psutil.Error:
        procs = [p]
    for q in procs:
        try:
            q.kill()
        except psutil.Error:
            pass


def _killpg(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


# ---- a PTY-driven child ---------------------------------------------------------------------

class PtyProc:
    """A child on a pseudo terminal (stdout and stderr merged, as a user sees them), read by a
    thread into a buffer; `expect` polls that buffer against a deadline."""

    def __init__(self, argv: Sequence[str], *, cwd: Path, env: dict[str, str], sandbox: Sandbox,
                 cols: int = 120, rows: int = 40) -> None:
        self.argv = list(argv)
        self.sandbox = sandbox
        master, slave = pty.openpty()
        import fcntl
        import struct
        import termios
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        # The slave must be the child's CONTROLLING terminal (as in a real terminal), or Ctrl-C (0x03) is just a
        # byte and never becomes SIGINT: `login_tty` does setsid + TIOCSCTTY.
        self.proc = subprocess.Popen(self.argv, cwd=cwd, env=env, stdin=slave, stdout=slave, stderr=slave,
                                     preexec_fn=lambda: os.login_tty(0), close_fds=True)
        os.close(slave)
        self._master = master
        self._buf = bytearray()
        self._cond = threading.Condition()
        self._eof = False
        self._reader = threading.Thread(target=self._read, name="pty-reader", daemon=True)
        self._reader.start()

    def _read(self) -> None:
        while True:
            try:
                ready, _, _ = select.select([self._master], [], [], 0.2)
                if not ready:
                    if self.proc.poll() is not None and not self._drain_possible():
                        break
                    continue
                data = os.read(self._master, 65536)
            except OSError:
                break
            if not data:
                break
            with self._cond:
                self._buf += data
                self._cond.notify_all()
        with self._cond:
            self._eof = True
            self._cond.notify_all()

    def _drain_possible(self) -> bool:
        try:
            return bool(select.select([self._master], [], [], 0)[0])
        except (OSError, ValueError):
            return False

    @property
    def output(self) -> str:
        with self._cond:
            return self._buf.decode("utf-8", "replace")

    def mark(self) -> int:
        """A position in the output; pass it to `expect(after=)` to ignore everything before."""
        with self._cond:
            return len(self._buf)

    def seen(self, text: str, *, after: int = 0) -> bool:
        """True when `text` is already in the output (after `after`); never waits."""
        with self._cond:
            return text in self._buf[after:].decode("utf-8", "replace")

    def expect(self, text: str, *, timeout: float = CALL_TIMEOUT_S, after: int = 0) -> str:
        """Block until `text` is in the output (after `after`), or fail with the output and the model log."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                tail = self._buf[after:].decode("utf-8", "replace")
                if text in tail:
                    return tail
                left = deadline - time.monotonic()
                if left <= 0 or (self._eof and text not in tail):
                    break
                self._cond.wait(min(left, 0.5))
        raise AssertionError(f"{text!r} never appeared (exited={self.proc.poll()}).\n"
                             + self.sandbox.diagnostics(f"--- pty output ---\n{self.output[-4000:]}"))

    def send(self, data: str) -> None:
        os.write(self._master, data.encode())

    def sendline(self, line: str) -> None:
        self.send(line + "\r")

    def eof(self) -> None:
        self.send("\x04")

    def signal(self, sig: int) -> None:
        """Signal the child itself (what `kill <pid>` does), not its whole group."""
        os.kill(self.proc.pid, sig)

    def wait(self, timeout: float = EXIT_TIMEOUT_S) -> int:
        try:
            return self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            raise AssertionError(f"did not exit within {timeout}s.\n"
                                 + self.sandbox.diagnostics(f"--- pty output ---\n{self.output[-4000:]}")) from None

    def close(self) -> None:
        if self.proc.poll() is None:
            _killpg(self.proc.pid)
            self.proc.wait()
        _killpg(self.proc.pid)
        try:
            os.close(self._master)
        except OSError:
            pass


# ---- the TUI under tui-test -------------------------------------------------------------------

class Tui:
    """The Textual TUI driven through `tui-test` on a session of its own (parallel-safe)."""

    READY = "model: scripted-1"  # the status line once the runner is attached (the composer shows earlier)
    BUSY = "Ctrl+S to stop"      # on screen while a turn runs

    def __init__(self, sandbox: Sandbox, args: list[str], cols: int, rows: int) -> None:
        self.sb = sandbox
        self.args = args
        self.cols, self.rows = cols, rows
        self.session = f"hermetic-{sandbox.token[:12]}"
        # tui-test keeps its socket at $HOME/.tui-test/<session>.sock, and under xdist the sandbox HOME
        # (.../popen-gwN/<test>/home) pushes that past the 107-byte AF_UNIX limit: the daemon never
        # listens. tui-test gets a short HOME of its own; the TUI child still gets the sandbox's (start).
        self._tt_home = tempfile.mkdtemp(prefix="tt-", dir="/tmp")
        self._env = {**sandbox.env(), "HOME": self._tt_home}

    def _tt(self, *args: str, check: bool = True, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
        cp = subprocess.run(
            ["tui-test", "--session", self.session, *args], env=self._env, cwd=self.sb.ws,
            capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)
        if check and cp.returncode != 0:
            raise AssertionError(f"tui-test {' '.join(args)} -> {cp.returncode}\n{cp.stdout}\n{cp.stderr}\n"
                                 + self.sb.diagnostics(self._screen_quiet()))
        return cp

    def _screen_quiet(self) -> str:
        try:
            return "--- screen ---\n" + subprocess.run(
                ["tui-test", "--session", self.session, "text"], env=self._env, capture_output=True,
                encoding="utf-8", errors="replace", timeout=15).stdout
        except (subprocess.SubprocessError, OSError):
            return "(no screen)"

    def start(self, ready_timeout_s: float = CALL_TIMEOUT_S) -> None:
        self._tt("run", "--cols", str(self.cols), "--rows", str(self.rows), "--cwd", str(self.sb.ws),
                 "--env", f"HOME={self.sb.home}", "--", *ziro_argv(), *self.args)
        self.wait_text(self.READY, ready_timeout_s)

    def screen(self) -> str:
        return self._tt("text").stdout

    def wait_text(self, text: str, timeout_s: float = CALL_TIMEOUT_S, *, gone: bool = False) -> None:
        """Return the moment `text` is on screen (or off it, `gone=True`)."""
        args = ["expect", "text", text, "--timeout", str(int(timeout_s * 1000))]
        if gone:
            args.append("--not")
        cp = self._tt(*args, check=False, timeout=timeout_s + 30)
        if cp.returncode != 0:
            raise AssertionError(f"{'still on' if gone else 'never on'} screen: {text!r} (tui-test exit "
                                 f"{cp.returncode}: {cp.stderr.strip()})\n" + self.sb.diagnostics(self._screen_quiet()))

    def submit(self, text: str) -> None:
        self._tt("submit", text)

    def settle(self, timeout_s: float = CALL_TIMEOUT_S) -> None:
        """Return once no activity spinner (a braille glyph) has been on screen for two reads in a row: a command
        or a plugin hot-load that is still running QUEUES the next line instead of running it, so a test that
        cannot name a result text waits for the UI to be idle."""
        calm = 0
        deadline = time.monotonic() + timeout_s
        while calm < 2:
            if time.monotonic() > deadline:
                raise AssertionError("the TUI never went idle\n" + self.sb.diagnostics(self._screen_quiet()))
            calm = calm + 1 if not _SPINNER.search(self.screen()) else 0
            time.sleep(0.15)

    def type(self, text: str) -> None:
        """Type without Enter (a palette is filtered by what is typed)."""
        self._tt("type", text)

    def signal(self, name: str) -> None:
        """Send a signal (`SIGTERM`, `SIGHUP`, ...) to the TUI process itself."""
        self._tt("signal", name)

    def write(self, data: str) -> None:
        """Raw bytes to the terminal in ONE call (a double-tap that must land inside a short window)."""
        self._tt("write", data)

    def press(self, *keys: str) -> None:
        for k in keys:
            self._tt("key", "press", k)

    def exit_code(self, timeout_s: float = EXIT_TIMEOUT_S) -> int:
        """Wait for the child to exit and return its code."""
        cp = self._tt("wait", "exit", "--timeout", str(int(timeout_s * 1000)), check=False, timeout=timeout_s + 30)
        if cp.returncode != 0:
            raise AssertionError(f"the TUI did not exit within {timeout_s}s\n"
                                 + self.sb.diagnostics(self._screen_quiet()))
        for line in self._tt("state").stdout.splitlines():  # `get exit-code` tracks shell commands only
            if line.startswith("exited:"):
                return int(line.split(":", 1)[1])
        raise AssertionError("tui-test state has no `exited:` line")

    def quit(self) -> int:
        """`/quit`, then the exit code."""
        self.submit("/quit")
        return self.exit_code()

    def close(self) -> None:
        self._tt("close", check=False, timeout=30)
        self._tt("daemon", "stop", check=False, timeout=30)
        shutil.rmtree(self._tt_home, ignore_errors=True)


_SPINNER = re.compile("[\u2800-\u28ff]")


def poll(cond: Callable[[], bool], what: str, *, timeout_s: float = CALL_TIMEOUT_S,
         interval_s: float = 0.05) -> None:
    """Poll `cond` against a deadline (no fixed sleeps)."""
    deadline = time.monotonic() + timeout_s
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out after {timeout_s}s waiting for: {what}")
        time.sleep(interval_s)
