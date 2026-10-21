"""Kill a process together with its children (import-light, stdlib only).

Shared by the shell tools, the CC hook runner and the plugin fetchers: a bare
``proc.kill`` orphans a child's own children (``ssh``, a credential helper, a
shell's pipeline). The caller starts the process in its own group
(``start_new_session`` on POSIX, ``CREATE_NEW_PROCESS_GROUP`` on Windows) so
the whole tree can be killed at once.
"""

from __future__ import annotations

import os
import signal
import subprocess
from typing import Protocol

__all__ = ["CREATE_NEW_PROCESS_GROUP", "kill_tree"]

CREATE_NEW_PROCESS_GROUP = 0x00000200


class _Process(Protocol):
    """A ``subprocess.Popen`` or an ``asyncio`` process."""

    @property
    def pid(self) -> int: ...

    def kill(self) -> None: ...


def kill_tree(proc: _Process) -> None:
    """Kill the process AND its children. Never raises.

    The group is only signalled when the child leads its own (``pgid == pid``)
    and that group is not ours: a child started without its own session would
    otherwise take the caller and its siblings down. A leader that was already
    reaped has no group id to read; its pid is still the group id of the
    children it left behind.
    """
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        else:
            # POSIX-only; resolved dynamically so mypy on Windows doesn't flag the
            # platform-specific os/signal attributes that are absent there.
            killpg = getattr(os, "killpg")
            getpgid = getattr(os, "getpgid")
            sigkill = getattr(signal, "SIGKILL")
            try:
                pgid = getpgid(proc.pid)
            except ProcessLookupError:
                pgid = proc.pid
            if pgid != proc.pid or pgid == getpgid(0):
                proc.kill()
            else:
                killpg(pgid, sigkill)
    except Exception:  # noqa: BLE001 - a process that is already gone is fine
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
