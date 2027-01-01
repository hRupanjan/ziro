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
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol

__all__ = [
    "CREATE_NEW_PROCESS_GROUP", "cancel_session", "cancelled", "defer_signal", "kill_all", "kill_tree", "reset_cancel",
    "spawning", "sweep_orphans", "track", "tree_pids", "untrack", "wait_spawns",
]

CREATE_NEW_PROCESS_GROUP = 0x00000200


class _Process(Protocol):
    """A ``subprocess.Popen`` or an ``asyncio`` process."""

    @property
    def pid(self) -> int: ...

    def kill(self) -> None: ...


def tree_pids(pid: int) -> dict[int, float]:
    """``{pid: create time}`` of ``pid`` and every descendant it has now (just ``pid``, or nothing, when they
    cannot be read). The create time tells a real child from a process that only inherited a recycled
    parent id. Never raises."""
    found: dict[int, float] = {}
    try:
        import psutil

        root = psutil.Process(pid)
        for p in (root, *root.children(recursive=True)):
            found[p.pid] = p.create_time()
    except Exception:  # noqa: BLE001 - a process that is already gone has none
        pass
    return found


def sweep_orphans(dead: dict[int, float]) -> None:
    """Kill the processes that are children of one of the ``dead`` processes. Never raises.

    ``taskkill /T`` walks a snapshot of the tree, so a child that its parent created while the kill ran
    survives it, and on Windows an orphan keeps its parent's id. A shell that had just started its command
    (a monitor or hook stopped at once) left that command running, holding its output files. A candidate
    counts only when it started AFTER its parent did, so a process that merely carries a recycled pid as its
    parent id is never touched, nor is the child of a LIVE process that took over a dead one's pid.
    ``dead`` grows with every process killed here, so grandchildren are found too."""
    try:
        import psutil

        # psutil's own one-snapshot parent map (16 ms): process_iter(["ppid"]) takes seconds on Windows
        ppid_map = getattr(psutil._psplatform, "ppid_map", None)  # type: ignore[attr-defined]
        if ppid_map is None:
            return
        me = os.getpid()
        for _ in range(3):
            found = False
            for pid, ppid in ppid_map().items():
                parent_started = dead.get(ppid)
                if parent_started is None or pid == me or pid in dead:
                    continue
                try:
                    proc = psutil.Process(pid)
                    started = proc.create_time()
                    if started < parent_started:
                        continue
                    try:
                        reused = abs(psutil.Process(ppid).create_time() - parent_started) > 0.001
                    except psutil.Error:
                        reused = False  # the parent is gone: this is its orphan
                    if reused:  # a newer process took the dead one's pid, and this is ITS child
                        continue
                    dead[pid] = started
                    found = True
                    proc.kill()
                except psutil.Error:
                    pass
            if not found:
                break
            time.sleep(0.05)
    except Exception:  # noqa: BLE001 - best effort, the tree kill already ran
        pass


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
            from ziro.core import winjob

            tree = tree_pids(proc.pid)
            winjob.terminate(proc.pid)  # a job holds the orphans of a leader or a middle process that died first
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            sweep_orphans(tree)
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


# --- the registry of own-session children ---------------------------------------------------------------
# Every plugin child (npm/git, a hook, a monitor, the headers helper) is started in its OWN session, so a
# hangup or a SIGTERM that ends the process never reaches it. One registry lets a front end's teardown and
# its signal handler end them all, and lets a waiting loop see that the session is over.

_TRACKED: dict[int, tuple[_Process, str]] = {}  # pid -> (process, name of the thread that started it)
_LOCK = threading.RLock()  # re-entrant: a signal handler runs on a thread that may hold it
_CANCELLED = threading.Event()
_SPAWNING: dict[int, int] = {}  # thread id -> depth of spawning()
_PENDING: dict[int, set[int]] = {}  # thread id -> signals that arrived while it was spawning


@contextmanager
def spawning() -> Iterator[None]:
    """Hold while a child exists that ``track`` does not know yet (#177): wrap the spawn, the Windows
    ``adopt`` and ``track``. A signal that arrives on this thread meanwhile is sent again on the way out."""
    me = threading.get_ident()
    with _LOCK:
        _SPAWNING[me] = _SPAWNING.get(me, 0) + 1
    try:
        yield
    finally:
        with _LOCK:
            _SPAWNING[me] -= 1
            done = not _SPAWNING[me]
            if done:
                del _SPAWNING[me]
        if done:  # only after the count is gone: a signal from here on is handled at once
            for sig in _PENDING.pop(me, ()):
                signal.raise_signal(sig)


def defer_signal(sig: int) -> bool:
    """For a signal handler: True when this thread is spawning, and ``sig`` is kept for later."""
    me = threading.get_ident()
    if me not in _SPAWNING:
        return False
    _PENDING.setdefault(me, set()).add(sig)
    return True


def wait_spawns(timeout: float = 1.0) -> None:
    """Wait until no other thread is spawning, at most ``timeout``. It polls: a signal handler may have
    interrupted the holder of any lock."""
    me = threading.get_ident()
    end = time.monotonic() + timeout
    while any(t != me for t in list(_SPAWNING)) and time.monotonic() < end:
        time.sleep(0.01)


def _finished(proc: _Process) -> bool:
    poll = getattr(proc, "poll", None)
    if callable(poll):
        return poll() is not None
    return getattr(proc, "returncode", None) is not None


def track(proc: _Process) -> bool:
    """Register a child. False (and the tree is killed) when the session is already over."""
    if _CANCELLED.is_set():
        kill_tree(proc)
        return False
    if not isinstance(getattr(proc, "pid", None), int):  # not a real process (a test double)
        return True
    with _LOCK:
        for pid, (other, _owner) in list(_TRACKED.items()):  # a finished child is dropped here, its pid may be reused
            if _finished(other):
                _TRACKED.pop(pid, None)
        _TRACKED[proc.pid] = (proc, threading.current_thread().name)
    return True


def untrack(proc: _Process) -> None:
    if not isinstance(getattr(proc, "pid", None), int):
        return
    with _LOCK:
        held = _TRACKED.get(proc.pid)
        if held is not None and held[0] is proc:
            del _TRACKED[proc.pid]


def kill_all(thread_name: str | None = None) -> None:
    """Kill the process tree of every registered child that is still running. Never raises.

    ``thread_name`` limits it to the children started by that thread (the auto-update thread's
    package manager and git, ended at teardown while a SessionEnd hook may still run)."""
    with _LOCK:
        procs = [p for p, owner in _TRACKED.values() if thread_name is None or owner == thread_name]
        for p in procs:
            _TRACKED.pop(p.pid, None)
    for proc in procs:
        try:
            if not _finished(proc):
                kill_tree(proc)
        except Exception:  # noqa: BLE001
            pass


def cancelled() -> bool:
    return _CANCELLED.is_set()


def cancel_session() -> None:
    """The session is over: kill every registered child, and refuse to start another one."""
    _CANCELLED.set()
    wait_spawns()  # a child being spawned right now is killed by its own ``track``
    kill_all()


def reset_cancel() -> None:
    """Allow children again (a new session in the same process, and tests)."""
    _CANCELLED.clear()
