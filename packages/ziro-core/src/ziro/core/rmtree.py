"""``shutil.rmtree`` that also removes what Windows refuses to delete.

A git clone keeps its pack files read-only, and Windows will not unlink a read-only file (POSIX only
asks about the directory). ``shutil.rmtree(ignore_errors=True)`` then silently leaves the tree behind:
a staged plugin kept its ``.git`` and the install failed with "could not remove", and an uninstalled
plugin left its folder. The handler clears the read-only attribute (and, on POSIX, makes the parent
writable) and tries again."""

from __future__ import annotations

import os
import shutil
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path

__all__ = ["rmtree"]

_WRITABLE = stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC
_RETRIES = 3  # a scanner or an indexer may hold a file for a moment (WinError 32)


def _unlock(path: str) -> None:
    for target in (path, os.path.dirname(path)):
        try:
            os.chmod(target, _WRITABLE)  # on Windows this only clears the read-only attribute
        except OSError:
            pass


def _retry(func: Callable[[str], object], path: str, ignore_errors: bool) -> None:
    for attempt in range(_RETRIES):
        _unlock(path)
        try:
            func(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt == _RETRIES - 1:
                if not ignore_errors:
                    raise
                return
            time.sleep(0.05 * (attempt + 1))


def rmtree(path: str | Path, *, ignore_errors: bool = False) -> None:
    """Remove a tree, read-only files included. With ``ignore_errors`` it keeps going past what it cannot remove."""
    if sys.version_info >= (3, 12):
        def onexc(func: Callable[[str], object], target: str, exc: BaseException) -> None:
            if isinstance(exc, PermissionError):
                _retry(func, target, ignore_errors)
            elif not ignore_errors and not isinstance(exc, FileNotFoundError):
                raise exc

        shutil.rmtree(path, onexc=onexc)
    else:
        def onerror(func: Callable[[str], object], target: str, info: tuple[object, BaseException, object]) -> None:
            exc = info[1]
            if isinstance(exc, PermissionError):
                _retry(func, target, ignore_errors)
            elif not ignore_errors and not isinstance(exc, FileNotFoundError):
                raise exc

        shutil.rmtree(path, onerror=onerror)  # type: ignore[arg-type]  # the pre-3.12 signature
