"""F10 Shell Execution — the ``run_shell`` deferred tool + its safety machinery.

The tool body is dumb: it asks a pure ``ShellGate`` for a verdict, then hands the
approved command to an executor (host ``create_subprocess_shell`` by default, or a
pluggable sandbox launcher via ``create_subprocess_exec`` when ``mode=sandbox``).
Every tool-local safety decision lives in ``ShellGate``; the executor is the swap
point between host and sandbox. The real security boundary is the F06 permission
gate + HITL that wraps every tool call (``app/graph/nodes.py``) — ``ShellGate`` is
a footgun backstop, not a containment layer.

Defense in depth:
    load denylist  →  F06 permission (ask+HITL)  →  ShellGate  →  Executor (host|sandbox)
"""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import signal
from pathlib import Path
from typing import Annotated

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool
from loguru import logger

from app.core.paths import PROJECT_ROOT
from app.tools.shell_models import GateDecision, ShellConfig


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


class ShellGate:
    """Pure decision object — no side effects. Built once from ``ShellConfig``."""

    def __init__(self, cfg: ShellConfig):
        self._cfg = cfg
        root = Path(cfg.workdir) if cfg.workdir else PROJECT_ROOT
        self._root = root.resolve()
        self._allow = [re.compile(p) for p in cfg.allow]
        self._deny = [re.compile(p) for p in cfg.effective_deny]

    @property
    def root(self) -> Path:
        return self._root

    def check(self, command: str, cwd: str | None) -> GateDecision:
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
        argv: list[str] = []
        if not cfg.use_shell or cfg.mode == "sandbox":
            arg_posix = True if cfg.mode == "sandbox" else (os.name != "nt")
            try:
                argv = shlex.split(command, posix=arg_posix)
            except ValueError as exc:
                return GateDecision(allow=False, reason=f"unparseable command: {exc}")
            if not argv:
                return GateDecision(allow=False, reason="empty command")

        # 4) optional cwd confinement.
        target = (self._root / cwd).resolve() if cwd else self._root
        if cfg.confine:
            try:
                target.relative_to(self._root)
            except ValueError:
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

    async def _spawn(command: str, decision: GateDecision, env: dict):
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
            # with backslashes isn't mangled by POSIX escape handling — matches the
            # gate's argv parsing convention.
            launcher = shlex.split(
                cfg.sandbox_launcher.format(
                    workdir=gate.root,
                    cwd=decision.resolved_cwd,
                    image=cfg.sandbox_image,
                ),
                posix=(os.name != "nt"),
            )
            return await asyncio.create_subprocess_exec(
                *launcher, *decision.argv, **kwargs
            )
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
        decision = gate.check(command, cwd)
        if not decision.allow:
            logger.warning(
                "run_shell blocked: {} | command={!r}", decision.reason, command
            )
            return f"[blocked: {decision.reason}]"

        env = _scrub_env(cfg.env_passthrough)
        try:
            proc = await _spawn(command, decision, env)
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

        out_s, _ = _cap_shell_output(out.decode("utf-8", "replace"), cfg.max_output_bytes)
        err_s, _ = _cap_shell_output(err.decode("utf-8", "replace"), cfg.max_output_bytes)
        parts = [f"exit_code={proc.returncode}"]
        if out_s.strip():
            parts.append(f"stdout:\n{out_s}")
        if err_s.strip():
            parts.append(f"stderr:\n{err_s}")
        return "\n".join(parts)

    return [run_shell]
