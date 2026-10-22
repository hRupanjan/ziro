"""Path and file-URI helpers for the LSP client (Windows and POSIX).

Incoming URIs come from a plugin-controlled process, so ``uri_to_path`` treats
them as hostile: it returns ``None`` instead of raising, accepts only absolute
``file:`` URIs, refuses ``..`` segments and NUL bytes, and can confine the result
to a root."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote, urlparse

_MAX_URI_CHARS = 32 * 1024
_DRIVE_PREFIX = re.compile(r"/[A-Za-z]:")


def path_to_uri(path: Path) -> str:
    return Path(os.path.abspath(path)).as_uri()


def _local_path_text(uri: str, *, windows: bool) -> str | None:
    """The native path text of a ``file:`` URI, percent-decoded exactly once.
    ``windows`` selects the drive-letter and UNC forms (a parameter so the
    Windows branch is testable on any platform)."""
    if len(uri) > _MAX_URI_CHARS:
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
    local = host.lower() in ("", "localhost")
    if windows:
        if _DRIVE_PREFIX.match(raw):
            raw = raw[1:]  # "/d:/x" -> "d:/x"
        text = raw.replace("/", "\\")
        if not local:
            text = f"\\\\{host}{text}"  # UNC
        absolute = PureWindowsPath(text).is_absolute()
    else:
        if not local:
            return None  # a remote host is not a local file
        text = raw
        absolute = text.startswith("/")
    parts = re.split(r"[\\/]", text) if windows else text.split("/")
    if not absolute or ".." in parts:
        return None
    return text


def _within(path: Path, root: Path) -> bool:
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
    path = Path(text)
    if root is not None and not _within(path, root):
        return None
    return path


def path_key(path: Path) -> str:
    """Comparison key: absolute and case-normalized (drive letter case on Windows)."""
    return os.path.normcase(os.path.abspath(path))


def uri_key(uri: str, *, root: Path | None = None) -> str | None:
    path = uri_to_path(uri, root=root)
    return path_key(path) if path is not None else None
