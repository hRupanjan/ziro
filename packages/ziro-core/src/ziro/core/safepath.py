"""The relative-path check shared by the source layer and the plugin fetchers.

Import-light (stdlib only): ``ziro.sources`` pulls in langgraph, so a light
caller imports the check from here and ``ziro.sources.base`` re-exports it.
"""

from __future__ import annotations

import os
import stat
from typing import Any

__all__ = ["UnsafePathError", "check_rel_path", "is_link", "which_on_path", "windows_name_problem"]

# Names Windows maps to a device (with or without an extension: ``nul.txt`` is still ``nul``).
_WIN_DEVICES = frozenset({"con", "prn", "aux", "nul", "conin$", "conout$", *(f"com{i}" for i in range(1, 10)),
                          *(f"lpt{i}" for i in range(1, 10))})


class UnsafePathError(ValueError):
    pass


def windows_name_problem(name: str) -> str:
    """Why ``name`` cannot be ONE directory name on Windows ("" when it can).

    A name that ends with a dot or a space loses it there (``foo.`` IS ``foo``: two plugins would share a
    folder), and a device name (``con``, ``nul``, ``aux``, ``com1``) never creates a folder. The check runs
    on every OS: a Ziro home that is synced to a Windows machine must stay valid."""
    if name.endswith((".", " ")):
        return "ends with a dot or a space"
    if name.split(".", 1)[0].rstrip(" ").casefold() in _WIN_DEVICES:
        return "is a Windows device name"
    return ""


def check_rel_path(path: str) -> str:
    if not path or path.startswith("/") or "\\" in path or ":" in path or any(not p or p == ".." for p in path.split("/")):
        raise UnsafePathError(f"unsafe relative path: {path!r}")
    return path


def which_on_path(name: str, *, windows: bool = os.name == "nt") -> str | None:
    """``name`` as an executable in an absolute entry of PATH, or None.

    ``shutil.which`` searches the current directory first on Windows, and the cwd is a checkout that may be
    hostile (a planted ``npm.bat`` or ``node.exe``). An empty or relative PATH entry means the cwd as well,
    so only absolute entries are looked at, and each candidate is joined to its own entry by hand."""
    dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d and os.path.isabs(d)]
    names = [name]
    if windows:
        exts = [e for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e]
        if not any(name.lower().endswith(e.lower()) for e in exts):
            names = [name + e for e in exts]
    for d in dirs:
        for n in names:
            found = os.path.join(d, n)
            if os.path.isfile(found) and os.access(found, os.X_OK):
                return found
    return None


_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003  # the stat module defines it on Windows only
_NT = os.name == "nt"
_lstat = os.lstat  # seams for the tests: a junction cannot be built off Windows


def is_link(path: Any) -> bool:
    """A symlink, or on Windows a junction (``is_symlink()`` is False for it, and ``copytree`` walks into it).

    ``path`` is a path or a ``DirEntry``. Only the junction's own reparse tag counts, not every reparse point:
    OneDrive placeholders and other cloud files carry one too and are ordinary files. Never raises."""
    try:
        entry = isinstance(getattr(path, "path", None), str)  # a DirEntry (or a proxy of one)
        if entry and path.is_symlink():
            return True
        if entry and not _NT:  # no junctions: skip the extra stat
            return False
        st = _lstat(path.path if entry else path)
        return stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) == _IO_REPARSE_TAG_MOUNT_POINT
    except OSError:
        return False
