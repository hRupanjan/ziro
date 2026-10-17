from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

ScopeKind = Literal["user", "project", "agent"]
Origin = Literal["agent", "extractor", "import"]


@dataclass(frozen=True)
class Scope:
    kind: ScopeKind
    id: str
    user_id: str = ""
    workspace: str | None = None


@dataclass(frozen=True)
class MemoryEntry:
    id: str
    scope: Scope
    title: str
    description: str


@dataclass(frozen=True)
class MemoryIndex:
    entries: list[MemoryEntry]
    version: str


@dataclass(frozen=True)
class MemoryHit:
    entry: MemoryEntry
    snippet: str
    score: float


@dataclass(frozen=True)
class MemoryItem:
    id: str
    scope: Scope
    title: str
    description: str
    body: str
    type: str | None
    salience: float
    created_at: datetime
    updated_at: datetime
    origin: Origin


@dataclass(frozen=True)
class MemoryDraft:
    title: str
    description: str
    body: str
    type: str | None = None
    name: str | None = None


@dataclass(frozen=True)
class Accepted:
    id: str


@dataclass(frozen=True)
class Merged:
    into_id: str


@dataclass(frozen=True)
class Rejected:
    reason: str


SaveResult = Accepted | Merged | Rejected


class MemoryProvider(Protocol):
    async def index(self, scopes: list[Scope], budget_tokens: int) -> MemoryIndex: ...

    async def search(self, scopes: list[Scope], query: str, k: int) -> list[MemoryHit]: ...

    async def get(self, scope: Scope, id: str) -> MemoryItem | None: ...

    async def save(self, scope: Scope, draft: MemoryDraft, *, origin: Origin) -> SaveResult: ...

    async def forget(self, scope: Scope, id: str) -> bool: ...


@runtime_checkable
class MaintainableMemoryProvider(MemoryProvider, Protocol):
    async def maintain(self, scopes: list[Scope]) -> None: ...


def qualify(kind: ScopeKind, key: str) -> str:
    return f"{kind}:{key}"


def split_id(qid: str) -> tuple[ScopeKind, str] | None:
    kind, separator, key = qid.partition(":")
    if not separator or not key:
        return None
    if kind == "user":
        return "user", key
    if kind == "project":
        return "project", key
    if kind == "agent":
        return "agent", key
    return None


def render_entry(entry: MemoryEntry) -> str:
    # One line per entry: a newline in host or legacy text must not forge a section.
    return " ".join(f"- {entry.id}: {entry.description or entry.title}".splitlines())


__all__ = [
    "Accepted",
    "MaintainableMemoryProvider",
    "MemoryDraft",
    "MemoryEntry",
    "MemoryHit",
    "MemoryIndex",
    "MemoryItem",
    "MemoryProvider",
    "Merged",
    "Origin",
    "Rejected",
    "SaveResult",
    "Scope",
    "ScopeKind",
    "qualify",
    "render_entry",
    "split_id",
]
