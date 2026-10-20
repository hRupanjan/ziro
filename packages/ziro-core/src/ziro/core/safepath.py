"""The relative-path check shared by the source layer and the plugin fetchers.

Import-light (stdlib only): ``ziro.sources`` pulls in langgraph, so a light
caller imports the check from here and ``ziro.sources.base`` re-exports it.
"""

from __future__ import annotations

__all__ = ["UnsafePathError", "check_rel_path"]


class UnsafePathError(ValueError):
    pass


def check_rel_path(path: str) -> str:
    if not path or path.startswith("/") or "\\" in path or ":" in path or any(not p or p == ".." for p in path.split("/")):
        raise UnsafePathError(f"unsafe relative path: {path!r}")
    return path
