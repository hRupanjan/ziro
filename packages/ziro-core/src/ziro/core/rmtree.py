"""``shutil.rmtree`` that also removes what Windows refuses to delete.

A git clone keeps its pack files read-only, and Windows will not unlink a read-only file (POSIX only
asks about the directory). ``shutil.rmtree(ignore_errors=True)`` then silently leaves the tree behind:
a staged plugin kept its ``.git`` and the install failed with "could not remove", and an uninstalled
plugin left its folder. The handler adds the owner write bit (and, on POSIX, makes a parent folder inside
the tree writable) and tries again. It never follows a link and never touches anything outside the tree."""

from __future__ import annotations

import errno
import os
import shutil
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path

__all__ = ["remove_file", "rmtree"]

_RETRIES = 3  # a scanner or an indexer may hold a file for a moment (WinError 32)


def _owner_can_write(target: str) -> None:
    """Add the owner bits that let ``target`` be removed. Never follows a link and keeps every other bit."""
    try:
        mode = os.lstat(target).st_mode
        if stat.S_ISLNK(mode):
            return
        extra = stat.S_IWRITE | (stat.S_IREAD | stat.S_IEXEC if stat.S_ISDIR(mode) else 0)
        os.chmod(target, stat.S_IMODE(mode) | extra)  # on Windows this only clears the read-only attribute
    except OSError:
        pass


def _unlock(path: str, root: str) -> None:
    """Make ``path`` removable; its parent too, but only a folder inside the tree being removed."""
    _owner_can_write(path)
    parent = os.path.dirname(path)
    if parent == root or parent.startswith(root + os.sep):
        _owner_can_write(parent)


_ONE_ARG_REMOVERS = (os.unlink, os.remove, os.rmdir)


def _inside(path: str, root: str) -> bool:
    return os.path.normcase(path) == os.path.normcase(root) or os.path.normcase(path).startswith(
        os.path.normcase(root) + os.sep
    )


def _retry(
    func: Callable[..., object], path: str, root: str, ignore_errors: bool, seen: set[str]
) -> None:
    """Retry what ``shutil`` could not do with ``path``. Only the one-argument removers are called again as they
    were; a failure to open or list a folder (``os.open``, ``os.scandir``) makes the folder readable and removes
    it again as a tree, once. Between the failure and the retry a folder on the way may have been swapped for a
    link, so nothing is touched unless the parent still resolves inside the tree."""
    real_root = os.path.realpath(root)
    for attempt in range(_RETRIES):
        if path != root and not _inside(os.path.realpath(os.path.dirname(path)), real_root):
            if ignore_errors:
                return
            raise PermissionError(errno.EACCES, "the folder was replaced while it was being removed", path)
        _unlock(path, root)
        try:
            if func in _ONE_ARG_REMOVERS:
                func(path)
            elif path in seen:
                raise PermissionError(errno.EACCES, "the folder stays unreadable", path)
            else:
                seen.add(path)
                _rmtree(path, ignore_errors, root, seen)
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt == _RETRIES - 1:
                if not ignore_errors:
                    raise
                return
            time.sleep(0.05 * (attempt + 1))


def _rmtree(path: str | Path, ignore_errors: bool, root: str, seen: set[str]) -> None:
    if sys.version_info >= (3, 12):
        def onexc(func: Callable[..., object], target: str, exc: BaseException) -> None:
            if isinstance(exc, PermissionError):
                _retry(func, target, root, ignore_errors, seen)
            elif not ignore_errors and not isinstance(exc, FileNotFoundError):
                raise exc

        shutil.rmtree(path, onexc=onexc)
    else:
        def onerror(func: Callable[..., object], target: str, info: tuple[object, BaseException, object]) -> None:
            exc = info[1]
            if isinstance(exc, PermissionError):
                _retry(func, target, root, ignore_errors, seen)
            elif not ignore_errors and not isinstance(exc, FileNotFoundError):
                raise exc

        shutil.rmtree(path, onerror=onerror)  # type: ignore[arg-type]  # the pre-3.12 signature


def rmtree(path: str | Path, *, ignore_errors: bool = False) -> None:
    """Remove a tree, read-only files included. With ``ignore_errors`` it keeps going past what it cannot remove."""
    _rmtree(path, ignore_errors, os.path.abspath(path), set())


def remove_file(path: str | Path, *, tries: int = 10, delay: float = 0.1) -> None:
    """Unlink a file, waiting for a process that was just killed to let go of it.

    Windows refuses to delete a file another process still has open, and ``taskkill`` returns before the
    handles of the killed tree are closed: the output files of a stopped monitor were left behind
    (``unlink`` raised ``PermissionError``, which the callers swallow). Missing is fine; the last error is raised."""
    target = Path(path)
    for attempt in range(tries):
        try:
            target.unlink(missing_ok=True)
            return
        except PermissionError:
            if attempt == tries - 1:
                raise
            _owner_can_write(str(target))
            time.sleep(delay)
