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
import os
import re
import shlex
import shutil
import signal
from pathlib import Path
from typing import Annotated

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool
from loguru import logger

from ziro.core.paths import WORKSPACE_ROOT, resolve_scratch_dir
from ziro.tools.shell_models import GateDecision, ShellConfig

# F27: Git Bash install locations probed on Windows when interpreter=="bash" and no
# explicit bash_path is set. First hit wins; WSL is the final fallback.
_WIN_BASH_CANDIDATES = (
    r"C:\Program Files\Git\bin\bash.exe",
    r"C:\Program Files\Git\usr\bin\bash.exe",
    r"C:\Program Files (x86)\Git\bin\bash.exe",
)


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
    found = shutil.which("bash")
    if found:
        return [found, "-lc"]
    if shutil.which("wsl"):
        return ["wsl", "bash", "-lc"]
    raise RuntimeError(
        "interpreter=bash but no bash was found. Install Git for Windows or WSL, "
        "or set shell_policy.bash_path, or use interpreter=host."
    )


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


def _kill_tree(proc) -> None:
    """Kill the process AND its children (a bare ``proc.kill`` orphans children)."""
    try:
        if os.name == "nt":
            import subprocess

            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
            )
        else:
            # POSIX-only; resolved dynamically so mypy on Windows doesn't flag the
            # platform-specific os/signal attributes that are absent there.
            killpg = getattr(os, "killpg")
            getpgid = getattr(os, "getpgid")
            sigkill = getattr(signal, "SIGKILL")
            killpg(getpgid(proc.pid), sigkill)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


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
        return self._proc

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

    def close(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            _kill_tree(self._proc)
        self._proc = None


# Module-level registry: one session per (thread_id, session-key). Process-lifetime.
_SESSIONS: dict[str, PersistentBashSession] = {}


def close_bash_session(thread_id: str) -> None:
    """Kill + drop the persistent bash session for ``thread_id`` (thread switch /
    ``/clear`` / ``/reset``). No-op if none exists."""
    sess = _SESSIONS.pop(thread_id, None)
    if sess is not None:
        sess.close()


def close_all_bash_sessions() -> None:
    """Kill every persistent bash session (process shutdown)."""
    for sess in list(_SESSIONS.values()):
        sess.close()
    _SESSIONS.clear()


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
                argv = shlex.split(command, posix=(os.name != "nt"))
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


def make_shell_tool(cfg: ShellConfig):
    """Build the async ``run_shell`` deferred tool bound to ``cfg``."""
    gate = ShellGate(cfg)

    async def _spawn(
        command: str, decision: GateDecision, env: dict, scratch: str = ""
    ):
        kwargs: dict = dict(
            cwd=decision.resolved_cwd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        if os.name != "nt":
            kwargs["start_new_session"] = True  # own process group → killpg
        else:
            kwargs["creationflags"] = 0x00000200  # CREATE_NEW_PROCESS_GROUP

        if cfg.mode == "sandbox":
            assert cfg.sandbox_launcher is not None  # validator guarantees this
            # posix=(os.name != "nt") so a Windows launcher / interpolated workdir
            # with backslashes isn't mangled by POSIX escape handling.
            launcher = shlex.split(
                cfg.sandbox_launcher.format(
                    workdir=gate.root,
                    cwd=decision.resolved_cwd,
                    image=cfg.sandbox_image,
                    scratch=scratch,
                ),
                posix=(os.name != "nt"),
            )
            # F27: run a real bash INSIDE the sandbox so pipes/redirects/heredocs are
            # interpreted (previously the argv was split and shell features were lost).
            return await asyncio.create_subprocess_exec(
                *launcher, "bash", "-lc", command, **kwargs
            )
        if cfg.interpreter == "bash":
            # F27: hand the command verbatim to bash (Git Bash / WSL on Windows) so
            # quoting + heredocs behave identically on every OS.
            return await asyncio.create_subprocess_exec(
                *_resolve_bash(cfg), command, **kwargs
            )
        # interpreter == "host": legacy host default shell (cmd.exe / /bin/sh).
        if cfg.use_shell:
            return await asyncio.create_subprocess_shell(
                command, executable=cfg.shell_executable, **kwargs
            )
        return await asyncio.create_subprocess_exec(*decision.argv, **kwargs)

    @tool
    async def run_shell(
        command: str,
        config: Annotated[RunnableConfig, InjectedToolArg],
        cwd: str | None = None,
    ) -> str:
        """Run a shell command on the host (or in the configured sandbox) and return
        its output. Gated by the permission system — most calls require human
        approval. Use for local inspection, builds, tests, and scripted tasks.
        ``cwd`` is optional and resolves against the project root."""
        # Scratch: resolve the thread's scratch dir BEFORE the gate check, so
        # ``ShellGate.confine`` can accept a ``cwd`` under it (in addition to the
        # workspace root) and so shell-driven doc builds (pdflatex, pandoc, …) can
        # write intermediates outside the repo. Only computable when a thread_id
        # is present (e.g. a headless one-off call has none) — ``scratch_dir``
        # stays ``None`` in that case, and downstream consumers (the gate, the
        # sandbox launcher interpolation) degrade to "no scratch" rather than
        # erroring.
        configurable = config.get("configurable") or {}
        tid = configurable.get("thread_id")
        ws = configurable.get("workspace")
        scratch_dir: Path | None = None
        if tid:
            scratch_dir = resolve_scratch_dir(tid, Path(ws) if ws else None)
            scratch_dir.mkdir(parents=True, exist_ok=True)

        decision = gate.check(command, cwd, scratch_root=scratch_dir)
        if not decision.allow:
            logger.warning(
                "run_shell blocked: {} | command={!r}", decision.reason, command
            )
            return f"[blocked: {decision.reason}]"

        env = _scrub_env(cfg.env_passthrough)
        # F27: deterministic UTF-8 in the child so output encoding does not vary by
        # host locale (and Windows tools stop emitting cp1252).
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        if os.name != "nt":
            env.setdefault("LC_ALL", "C.UTF-8")

        if scratch_dir is not None:
            env["ZIRO_SCRATCH"] = str(scratch_dir)

        # F27 Phase 4: persistent-session path (bash host mode only). One bash per
        # thread_id keeps cd/venv/env across calls. Any other mode → oneshot below.
        if (
            cfg.session == "persistent"
            and cfg.interpreter == "bash"
            and cfg.mode == "host"
        ):
            thread_id = (config.get("configurable") or {}).get("thread_id") or "_default"
            sess = _SESSIONS.get(thread_id)
            if sess is None:
                try:
                    sess = PersistentBashSession(
                        _resolve_bash(cfg), decision.resolved_cwd, env, cfg.timeout_s
                    )
                except Exception as exc:  # no bash located
                    logger.warning("run_shell persistent spawn error: {}", exc)
                    return f"[error: {exc}]"
                _SESSIONS[thread_id] = sess
            # Only pass an explicit per-call cwd (None → stay where the session is, so
            # a prior `cd` persists — the whole point of the persistent session).
            try:
                out_raw, code = await sess.run(command, cwd)
            except asyncio.TimeoutError:
                sess.close()
                _SESSIONS.pop(thread_id, None)
                return f"[timeout: command exceeded {cfg.timeout_s}s and was killed]"
            except Exception as exc:  # session died mid-command → drop it, report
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

        try:
            proc = await _spawn(
                command, decision, env, scratch=str(scratch_dir) if scratch_dir else ""
            )
            try:
                out, err = await asyncio.wait_for(
                    proc.communicate(), timeout=cfg.timeout_s
                )
            except asyncio.TimeoutError:
                _kill_tree(proc)
                return f"[timeout: command exceeded {cfg.timeout_s}s and was killed]"
        except Exception as exc:  # spawn failure (bad executable, OS error, …)
            logger.warning("run_shell spawn error: {}", exc)
            return f"[error: {exc}]"

        # F27: normalize Windows CRLF so the model never sees \r noise in file
        # contents or command output.
        out_txt = out.decode("utf-8", "replace").replace("\r\n", "\n")
        err_txt = err.decode("utf-8", "replace").replace("\r\n", "\n")
        out_s, _ = _cap_shell_output(out_txt, cfg.max_output_bytes)
        err_s, _ = _cap_shell_output(err_txt, cfg.max_output_bytes)
        parts = [f"exit_code={proc.returncode}"]
        if out_s.strip():
            parts.append(f"stdout:\n{out_s}")
        if err_s.strip():
            parts.append(f"stderr:\n{err_s}")
        return "\n".join(parts)

    return [run_shell]
