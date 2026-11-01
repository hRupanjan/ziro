from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from ziro.core.safepath import UnsafePathError as UnsafePathError  # re-exported: callers import them from here
from ziro.core.safepath import check_rel_path as check_rel_path

Origin = Literal["bundled", "workspace", "plugin", "host"]
SKIP_DIRS = frozenset({"__pycache__", "node_modules"})


@runtime_checkable
class Source(Protocol):
    """A skill/subagent source.

    Optional hook, not declared here so existing sources stay valid: ``scan_pass()``
    returning a context manager. ``SkillLibrary.refresh`` holds it for the whole
    refresh, so a source can share one expensive scan across its per-skill lookups
    (``ZiroDefaults`` uses it for plugin skill dirs)."""

    id: str

    def files(self, prefix: str) -> list[str]: ...
    def read(self, path: str) -> str: ...
    def version(self) -> str: ...


@runtime_checkable
class LocalSource(Source, Protocol):
    def local_path(self, path: str) -> Path | None: ...


@dataclass(frozen=True)
class Diagnostic:
    source_id: str
    path: str
    message: str


def safe_id(name: str) -> bool:
    return bool(name) and ".." not in name and "/" not in name and "\\" not in name and not name.startswith((".", "__"))


_tokens = itertools.count(1)
_token_lock = threading.Lock()


def next_token() -> int:
    with _token_lock:
        return next(_tokens)
