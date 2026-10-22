"""Path and file-URI helpers for the LSP client (Windows and POSIX).

Incoming URIs come from a plugin-controlled process, so ``uri_to_path`` treats
them as hostile: it returns ``None`` instead of raising, accepts only absolute
LOCAL ``file:`` URIs (never a host, UNC, device or WebDAV form, on any platform),
refuses ``..`` segments and NUL bytes, and can confine the result to a root.

The result can still be any local file type (a FIFO, ``/dev/zero``): code that
READS a path taken from a URI must go through ``read_text_safe``, never
``Path.read_text``."""

from __future__ import annotations

import os
import re
import stat
import sys
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote, urlparse

_MAX_URI_CHARS = 32 * 1024
_DRIVE_PREFIX = re.compile(r"/[A-Za-z]:")
_WIN_DEVICES = frozenset({"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                          *(f"lpt{i}" for i in range(1, 10))})
READ_CAP = 8 * 1024 * 1024  # largest file `read_text_safe` returns by default
_SPECIAL_ROOTS = ("/proc", "/sys", "/dev")  # POSIX trees whose "regular" files are not files


def path_to_uri(path: Path) -> str:
    return Path(os.path.abspath(path)).as_uri()


def _local_path_text(uri: str, *, windows: bool) -> str | None:
    """The native path text of a ``file:`` URI, percent-decoded exactly once.
    ``windows`` selects the drive-letter and UNC forms (a parameter so the
    Windows branch is testable on any platform)."""
    if not isinstance(uri, str) or len(uri) > _MAX_URI_CHARS:
        return None
    try:
        parsed = urlparse(uri)
    except ValueError:
        return None
    if parsed.scheme != "file":
        return None
    raw = unquote(parsed.path)
    host = unquote(parsed.netloc)
    if "\0" in raw or "\0" in host:
        return None
    # a host (UNC share, device namespace `//./pipe`, WebDAV `host@SSL@443`) is never a local file
    if host.lower() not in ("", "localhost"):
        return None
    if windows:
        if _DRIVE_PREFIX.match(raw):
            raw = raw[1:]  # "/d:/x" -> "d:/x"
        text = raw.replace("/", "\\")
        absolute = PureWindowsPath(text).is_absolute() and text[1:2] == ":"  # a drive path, not `\\host`
        # `:` past the drive letter is an alternate data stream; a device name opens the device
        if ":" in text[2:] or any(p.split(".")[0].rstrip(" ").lower() in _WIN_DEVICES for p in text.split("\\")):
            return None
    else:
        text = raw
        absolute = text.startswith("/")
    if text[:2] in ("//", "\\\\"):  # `////host/share`, `\\.\pipe`, `\\?\`: a UNC or device path
        return None
    parts = re.split(r"[\\/]", text) if windows else text.split("/")
    if not absolute or ".." in parts:
        return None
    return text


def within(path: Path, root: Path) -> bool:
    try:
        real, base = os.path.realpath(path), os.path.realpath(root)
        return os.path.commonpath([os.path.normcase(real), os.path.normcase(base)]) == os.path.normcase(base)
    except (OSError, ValueError):
        return False


def uri_to_path(uri: str, *, root: Path | None = None) -> Path | None:
    """The local path of a ``file:`` URI; ``None`` for any other scheme, a
    relative or remote path, a ``..`` segment, a NUL byte, or (with ``root``) a
    path that resolves outside ``root``. Handles the percent-encoded drive form
    some servers send (``file:///d%3A/x.py``). Never raises."""
    text = _local_path_text(uri, windows=sys.platform == "win32")
    if text is None:
        return None
    try:
        path = Path(text)
    except (ValueError, OSError):
        return None
    if root is not None and not within(path, root):
        return None
    return path


def path_key(path: Path) -> str:
    """The one comparison key: symlinks resolved (a server publishes the real path of a file the
    client opened through a link) and case-normalized (drive letter case on Windows)."""
    return os.path.normcase(os.path.realpath(path))


def uri_key(uri: str, *, root: Path | None = None) -> str | None:
    path = uri_to_path(uri, root=root)
    return path_key(path) if path is not None else None


def read_text_safe(path: Path, *, max_bytes: int = READ_CAP) -> str | None:
    """The text of a REGULAR file of at most ``max_bytes``, else ``None``. The one way code
    reads a path that came from a URI: a FIFO, device, socket, ``/proc`` or ``/sys`` entry, a
    symlink swapped in after the check, or an oversize file is refused, and the open never
    blocks (``O_NONBLOCK``), so a hostile path cannot stall the LSP loop thread. Never raises."""
    try:
        real = os.path.realpath(path)
        if os.name != "nt" and real.startswith(tuple(r + "/" for r in _SPECIAL_ROOTS)):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(real, flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
                return None
            with os.fdopen(fd, "rb", closefd=False) as fh:
                data = fh.read(max_bytes + 1)  # the size can grow after the stat
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return None
    return data.decode("utf-8", errors="replace") if len(data) <= max_bytes else None
