"""Reads of untrusted files, and the read-only mode of a validation run.

``read_capped`` is the one reader for files a plugin tree controls: regular files only
(a FIFO or device is refused before it can block), at most ``limit`` bytes held in memory.
``read_only()`` marks the current context as a validation run: code that would create or
claim something under the user root (the plugin data dir) or read a whole tree (the content
hash) checks ``is_read_only()`` and computes without doing it. The mode also collects the
files that were too big, so the validator can report them.
"""

from __future__ import annotations

import contextlib
import os
import stat
from collections.abc import Iterator
from contextvars import ContextVar
from pathlib import Path

MAX_FILE_BYTES = 1024 * 1024  # a manifest, hooks file, skill or command is a few KB; more is not read


class UnsafeFile(OSError):
    """The file is not a regular file, or is larger than the cap."""


_BREACHES: ContextVar[list[Path] | None] = ContextVar("ziro_readonly_breaches", default=None)


def is_read_only() -> bool:
    return _BREACHES.get() is not None


@contextlib.contextmanager
def read_only() -> Iterator[list[Path]]:
    """Run a block in read-only mode; yields the files refused for size."""
    breaches: list[Path] = []
    token = _BREACHES.set(breaches)
    try:
        yield breaches
    finally:
        _BREACHES.reset(token)


def read_capped(path: Path, limit: int = MAX_FILE_BYTES) -> bytes:
    """The bytes of a regular file of at most ``limit`` bytes; ``UnsafeFile`` (an ``OSError``) otherwise.

    The file is opened non-blocking and checked with ``fstat`` on the open descriptor, so a FIFO
    never hangs the caller and there is no stat-then-open race."""
    # O_NONBLOCK / O_CLOEXEC do not exist on Windows (no FIFOs there; the fstat check below still applies).
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise UnsafeFile(f"{path.name} is not a regular file")
        data = fh.read(limit + 1)
    if len(data) > limit:
        breaches = _BREACHES.get()
        if breaches is not None:
            breaches.append(path)
        raise UnsafeFile(f"{path.name} is larger than {limit} bytes")
    return data


def read_text_capped(path: Path, limit: int = MAX_FILE_BYTES) -> str:
    """``Path.read_text(encoding="utf-8")`` (universal newlines) for a capped regular file."""
    text = read_capped(path, limit).decode("utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")
