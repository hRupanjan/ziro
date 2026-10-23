"""The relative-path check shared by the source layer and the plugin fetchers.

Import-light (stdlib only): ``ziro.sources`` pulls in langgraph, so a light
caller imports the check from here and ``ziro.sources.base`` re-exports it.
"""

from __future__ import annotations

__all__ = ["UnsafePathError", "check_rel_path", "windows_name_problem"]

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
