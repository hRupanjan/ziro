"""Process-wide cleanup for the language servers: an atexit hook and a SIGTERM/SIGHUP handler that
kills their process groups. Imports nothing heavy, so a front end calls ``install_process_hooks()``
at startup (on the main thread: only there can a signal handler be installed) at no cost to a session
without LSP."""

from __future__ import annotations

import atexit
import contextlib
import os
import signal
import threading
import time
import weakref
from collections.abc import Callable
from typing import Protocol

from ziro.core import proctree

SHUTDOWN_CEILING_S = 20.0  # `shutdown()` never blocks longer than this, whatever the servers' timeouts


class _Killable(Protocol):
    def shutdown(self) -> None: ...
    def kill_all_now(self) -> None: ...


LIVE: weakref.WeakSet[_Killable] = weakref.WeakSet()  # managers with a loop; the hooks end them together
_LOCK = threading.Lock()
_atexit_installed = False
_signals_installed = False
_unwind = False  # a one-shot command asked for SystemExit instead of the default kill (see install_process_hooks)


def _shutdown_live() -> None:
    """The atexit hook: every live manager shuts down at once, so exit time does not multiply."""
    with contextlib.suppress(Exception):
        proctree.cancel_session()  # plugin children (monitors, npm, git, hooks) go with the session
    threads = [threading.Thread(target=m.shutdown, daemon=True) for m in list(LIVE)]
    for t in threads:
        t.start()
    deadline = time.monotonic() + SHUTDOWN_CEILING_S + 3
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))


def _kill_live_now() -> None:
    with contextlib.suppress(Exception):
        proctree.cancel_session()
    for m in list(LIVE):
        with contextlib.suppress(Exception):
            m.kill_all_now()


def _chain_signal(signum: int, previous: Callable[..., object] | int | None) -> Callable[[int, object], None]:
    def handler(sig: int, frame: object) -> None:
        if proctree.defer_signal(sig):  # a child is not registered yet: run again when it is
            return
        _kill_live_now()
        if callable(previous):  # the application's own handler still runs
            previous(sig, frame)
            return
        if _unwind:  # the main thread unwinds, so the `finally` blocks (scratch dirs, locks) run
            raise SystemExit(128 + sig)
        signal.signal(sig, signal.SIG_DFL)  # the default action (end the process) as if we were not here
        os.kill(os.getpid(), sig)

    return handler


def install_process_hooks(*, unwind: bool = False) -> None:
    """Idempotent. ``unwind=True`` (a one-shot command such as ``plugin install``) makes the handler
    raise ``SystemExit(128 + signal)`` after the kill, instead of re-delivering the default action, so
    the command's cleanup runs; it only applies over the default action, not a handler the application
    installed. The atexit hook is installed at once; the SIGTERM/SIGHUP handler only from the main
    thread (a call from another thread leaves it for a later main-thread call), and only over the
    default action, or chained in front of a handler the application installed; an ignored signal
    stays ignored."""
    global _atexit_installed, _signals_installed, _unwind
    with _LOCK:
        _unwind = _unwind or unwind
        if not _atexit_installed:
            _atexit_installed = True
            atexit.register(_shutdown_live)
        if _signals_installed or threading.current_thread() is not threading.main_thread():
            return
        _signals_installed = True
        for name in ("SIGTERM", "SIGHUP"):
            signum = getattr(signal, name, None)
            if signum is None:
                continue
            try:
                previous = signal.getsignal(signum)
                if previous is not signal.SIG_IGN:
                    signal.signal(signum, _chain_signal(signum, previous if callable(previous) else None))
            except (ValueError, OSError):
                continue
