"""The read-only ``system_info`` core tool (F54, namespace ``system``).

Reports host facts the frozen ``<env>`` block leaves out, on demand. Never reads
or returns environment variables; hostname and username only with
``system_info_policy.include_identity``. Each section is built in isolation so
one failing lookup never sinks the call.
"""

from __future__ import annotations

import getpass
import json
import locale
import os
import platform
import socket
import sys
from collections.abc import Callable
from datetime import timezone
from pathlib import Path
from typing import Annotated

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, InjectedToolArg, tool

from ziro.context import env
from ziro.fs.scratch import SCRATCH_PREFIX
from ziro.sandbox.select import describe
from ziro.tools.shell_models import ShellConfig
from ziro.tools.system_info_models import SystemInfoConfig

SECTIONS: tuple[str, ...] = (
    "datetime", "os", "arch", "python", "shell", "workspace", "sandbox", "resources", "locale", "identity",
)
_Value = dict[str, object] | str


def _datetime() -> _Value:
    now = env._now()
    return {
        "local": now.isoformat(timespec="seconds"),
        "utc": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "timezone": env.tz_name(now),
        "utc_offset": env.utc_offset(now),
        "epoch": int(now.timestamp()),
    }


def _os() -> _Value:
    return {"family": platform.system().lower(), "release": env.os_release(), "version": platform.version()}


def _tilde(path: str) -> str:
    """``path`` with the home folder shown as ``~``, also when one of the two is reached through a link."""
    try:
        if not Path(path).is_absolute():  # a bare "cmd.exe" is not under any folder
            return path
        for home, target in ((Path.home(), Path(path)), (Path.home().resolve(), Path(path).resolve())):
            if target.is_relative_to(home):
                return str(Path("~") / target.relative_to(home))
    except (OSError, RuntimeError):  # no home, or a link loop
        pass
    return path


def _shell(shell_cfg: ShellConfig | None, include_identity: bool) -> _Value:
    label, path = env.resolve_shell(shell_cfg)
    if label == "unavailable":
        return label
    if not include_identity:  # the home dir names the user: identity off shows it as ~
        path = _tilde(path)
    return {"interpreter": label, "path": path}


def _workspace(config: RunnableConfig | None) -> _Value:
    root = ((config or {}).get("configurable") or {}).get("workspace")
    if not root:
        from ziro.core.paths import resolve_workspace_root

        root = resolve_workspace_root()
    # Scratch is reported as its URI prefix: the real temp path must not reach the model.
    return {"root": str(root), "scratch": SCRATCH_PREFIX}


def _resources() -> _Value:
    try:
        import psutil

        mem = psutil.virtual_memory()
        return {"cpu_count": os.cpu_count(), "memory_total": mem.total, "memory_available": mem.available}
    except Exception as exc:
        return {"error": type(exc).__name__}  # the message can name /proc files


def _locale() -> _Value:
    return {"language": locale.getlocale()[0], "encoding": locale.getpreferredencoding(False)}


def _identity() -> _Value:
    try:
        user = getpass.getuser()
    except Exception:
        user = "unknown"
    return {"hostname": socket.gethostname(), "username": user}


def make_system_info_tools(cfg: SystemInfoConfig, shell_cfg: ShellConfig | None) -> list[BaseTool]:
    """Build the ``system_info`` tool bound to ``cfg`` and the agent's shell config."""

    @tool
    def system_info(
        sections: list[str] | None = None,
        config: Annotated[RunnableConfig, InjectedToolArg] = None,  # type: ignore[assignment]  # langchain injects RunnableConfig only when annotated exactly RunnableConfig (not Optional); None default for direct .invoke() calls
    ) -> str:
        """Report host facts on demand: date and time, OS, CPU architecture, Python, shell, workspace, sandbox, CPU and memory, locale. Pass `sections` to pick some; omit it for all. Read-only; never returns environment variables."""
        builders: dict[str, Callable[[], _Value]] = {
            "datetime": _datetime,
            "os": _os,
            "arch": lambda: {"machine": platform.machine()},
            "python": lambda: {"version": platform.python_version(), "implementation": sys.implementation.name},
            "shell": lambda: _shell(shell_cfg, cfg.include_identity),
            "workspace": lambda: _workspace(config),
            "sandbox": lambda: describe(shell_cfg),
            "resources": _resources,
            "locale": _locale,
            "identity": _identity if cfg.include_identity else lambda: "disabled",
        }
        wanted = list(sections) if sections is not None else [
            s for s in SECTIONS if s != "identity" or cfg.include_identity
        ]
        result: dict[str, object] = {}
        unknown = [s for s in wanted if s not in builders]
        for name in wanted:
            if name in builders:
                try:
                    result[name] = builders[name]()
                except Exception:
                    result[name] = "unavailable"
        if unknown:
            result["unknown_sections"] = unknown
        return json.dumps(result)

    return [system_info]
