"""Atomic, tolerant file IO for the onboarding state files.

Every write goes to a temp file in the same directory then ``os.replace``, so
a crash mid-write can never leave a truncated registry/index; every read
treats a missing or corrupt file as empty (these files are rebuildable
metadata, never the source of truth)."""
from __future__ import annotations

import contextlib
import errno
import json
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from collections.abc import Callable, Iterator
from pathlib import Path

_last_stamp = ""


def monotonic_now() -> str:
    """UTC ISO timestamp, strictly increasing within this process. Callers that
    MRU-sort on a stamp column (``threads_index.threads_for``, ``users.list_users``)
    need distinct stamps across consecutive calls — the OS clock tick can be
    coarser than a microsecond (Windows), so a tie with the previous stamp is
    bumped by 1µs. Shared (not per-module) so any two call sites in the same
    process — even across ``users.py`` and ``threads_index.py`` — still order
    strictly relative to each other."""
    global _last_stamp
    stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    if stamp <= _last_stamp:
        stamp = (
            datetime.fromisoformat(_last_stamp) + timedelta(microseconds=1)
        ).isoformat(timespec="microseconds")
    _last_stamp = stamp
    return stamp


def read_text_retry(path: Path, *, windows: bool = os.name == "nt") -> str:
    """``path.read_text(utf-8)`` that waits out a writer's ``os.replace`` on Windows.

    While a file is being replaced a reader gets ``PermissionError`` for a moment. The callers read that as
    "no file" and went on with an empty state: an empty enabled-state map reads as "every plugin is on", an
    empty ledger as "nothing is installed". The replace takes microseconds, so wait for it (about a second)."""
    attempts = 50 if windows else 1
    for attempt in range(attempts):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.02)
    raise AssertionError("unreachable")  # pragma: no cover


def load_json(path: Path) -> dict:
    try:
        data = json.loads(read_text_retry(path))
    except Exception:  # noqa: BLE001 — missing / corrupt → empty
        return {}
    return data if isinstance(data, dict) else {}


def replace_file(src: str | Path, dst: str | Path, *, windows: bool = os.name == "nt") -> None:
    """``os.replace`` that also works while another handle has ``dst`` open on Windows.

    Windows refuses to replace a file that anything has open for reading (``PermissionError``, WinError 5):
    a ledger or a config that a second thread or process read at that instant was not saved, and the install
    that wrote it failed. A reader holds the file for microseconds, so wait for it (about a second at most)."""
    attempts = 50 if windows else 1
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.02)


def _atomic_write(path: Path, text: str, *, secret: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        if secret:
            try:
                os.chmod(tmp, 0o600)  # best-effort; no-op semantics on Windows
            except OSError:
                pass
        replace_file(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str, *, secret: bool = False) -> None:
    _atomic_write(path, text, secret=secret)


def atomic_write_json(path: Path, data: dict) -> None:
    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))


class _PathLock:
    """The thread lock of one lock file and how deep the holding thread has nested into it."""

    __slots__ = ("lock", "depth")

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.depth = 0


_PATH_LOCKS: dict[str, _PathLock] = {}
_PATH_LOCKS_GUARD = threading.Lock()


def _path_lock(key: str) -> _PathLock:
    with _PATH_LOCKS_GUARD:
        return _PATH_LOCKS.setdefault(key, _PathLock())


_DENIED_LIMIT_S = 60.0


def _lock_windows(fd: int, locking: Callable[[int, int, int], None], mode: int) -> None:
    """Take the ``msvcrt`` lock, waiting as long as ``flock`` does on POSIX: ``LK_LOCK`` alone gives up
    after about 10 s and the write then ran unlocked (#234). Only contention is retried. ``EACCES`` can
    also be a real denial, so it is waited on for a minute at most."""
    denied_since: float | None = None
    while True:
        try:
            locking(fd, mode, 1)
            return
        except OSError as exc:
            if exc.errno not in (errno.EDEADLK, errno.EACCES):
                raise
            if exc.errno == errno.EACCES:
                denied_since = time.monotonic() if denied_since is None else denied_since
                if time.monotonic() - denied_since > _DENIED_LIMIT_S:
                    raise
        time.sleep(0.05)


@contextlib.contextmanager
def file_lock(path: Path, *, lock_path: Path | None = None) -> Iterator[None]:
    """Hold an exclusive lock for ``path``'s read-modify-write (a thread lock
    plus a ``<path>.lock`` file lock, so other processes wait too).

    The thread lock is ONE PER LOCK FILE: a long hold (a bundle extraction) blocks only writers of
    the same path, never an unrelated write. A thread that takes the same lock again (nested) runs
    straight through: the outer call already holds the file lock, and a second ``flock`` on a new
    descriptor would wait for the first forever.

    ``lock_path`` puts the lock FILE somewhere else: a file written into a
    hashed tree (a project's ``.ziro``) would change that tree's hash and
    silently revoke the project's trust, so the lock of such a write lives
    outside it (keyed by the path it protects).

    A lock file that cannot be created or locked is not fatal: the write
    itself is still atomic.

    The ONE exception is a SYMLINK at the lock path on POSIX: the lock is
    opened with ``O_NOFOLLOW``, so a symlink planted there is refused, and
    the write is REFUSED too (an ``OSError``): a lock that acts on the file
    somebody else pointed it at is not a lock, and running the write
    unlocked is exactly what the lock is there to prevent. On Windows there
    is no ``O_NOFOLLOW``: the lock path is opened as it is (a symlink or a
    junction there is followed, so the lock protects the target rather than
    the path), and the write stays atomic.
    """
    lock = lock_path if lock_path is not None else path.with_name(path.name + ".lock")
    held = _path_lock(os.path.abspath(lock))
    with held.lock:
        if held.depth:
            held.depth += 1
            try:
                yield
            finally:
                held.depth -= 1
            return
        held.depth = 1
        fd: int | None = None
        try:
            try:
                lock.parent.mkdir(parents=True, exist_ok=True)
                flags = os.O_RDWR | os.O_CREAT
                if os.name != "nt":
                    # POSIX: a SYMLINKED lock file is refused (O_NOFOLLOW):
                    # the lock must never act on a file somebody else pointed
                    # it at.
                    flags |= getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(lock, flags, 0o600)
                # msvcrt locks a byte of the file, and a zero-length file has
                # none: the lock would fail and the write would run unlocked.
                # One byte makes the lock real (and is harmless elsewhere).
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
                if sys.platform == "win32":
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    _lock_windows(fd, msvcrt.locking, msvcrt.LK_LOCK)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_EX)
            except OSError as exc:
                if os.name != "nt" and exc.errno == errno.ELOOP:
                    # a symlink at the lock path: the write is refused
                    raise OSError(
                        errno.ELOOP,
                        f"the lock path {lock} is a symlink: the write is refused",
                    ) from None
                pass
            yield
        finally:
            held.depth = 0
            if fd is not None:
                try:
                    os.close(fd)  # closing releases the lock
                except OSError:
                    pass
