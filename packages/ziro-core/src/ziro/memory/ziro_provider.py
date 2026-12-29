from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from langgraph.store.base import BaseStore, Item
from loguru import logger

from ziro.core.paths import workspace_layer_keys
from ziro.memory.models import MemoryConfig, MemoryRecord
from ziro.memory.provider import (
    Accepted,
    MaintainableMemoryProvider,
    MemoryDraft,
    MemoryEntry,
    MemoryHit,
    MemoryIndex,
    MemoryItem,
    MemoryProvider,
    Merged,
    Origin,
    Rejected,
    SaveResult,
    Scope,
    ScopeKind,
    qualify,
    render_entry,
    split_id,
)
from ziro.memory.store import MemoryStore
from ziro.memory.validation import validate_draft

if TYPE_CHECKING:
    from ziro.memory.project_memory import Fact
    from ziro.sources import ProfileLike

ReflectFn = Callable[[list[MemoryRecord]], list[MemoryRecord]]
Layer = Literal["own", "inherited", "legacy"]
_NamespacedRecord = tuple[Item, MemoryRecord, int]


def agent_layers(scope: Scope, cfg: MemoryConfig) -> list[tuple[str, ...]]:
    if scope.kind != "agent":
        return []
    label = scope.id.replace(".", "_")  # langgraph rejects "." in a namespace label
    if scope.workspace is None:
        return [("memory", scope.user_id, label)]
    keys = [key.replace(".", "_") for key in workspace_layer_keys(Path(scope.workspace))]
    layers: list[tuple[str, ...]] = [("memory", scope.user_id, "_ws", keys[0], label)]
    if len(keys) > 1 and cfg.inherit_from_parent:
        layers.append(("memory", scope.user_id, "_ws", keys[1], label))
    layers.append(("memory", scope.user_id, label))
    return layers


class ZiroMemoryProvider:
    def __init__(self, store: BaseStore, cfg: MemoryConfig, *, reflector: ReflectFn | None = None):
        self.store = store
        self.cfg = cfg
        self.reflector = reflector

    def _layers(self, scope: Scope) -> list[tuple[str, ...]]:
        if scope.kind == "agent":
            return agent_layers(scope, self.cfg)
        if scope.kind == "user":
            return [("memory", scope.user_id, "_user")]
        return []

    def _items(self, namespace: tuple[str, ...], *, query: str | None = None, limit: int = 100) -> list[Item]:
        items: list[Item] = []
        offset = 0
        while True:
            page = self.store.search(namespace, query=query, limit=limit, offset=offset)
            items.extend(item for item in page if item.namespace == namespace)
            if len(page) < limit:
                return items
            offset += len(page)

    def _scope_records(self, scope: Scope) -> list[_NamespacedRecord]:
        records: list[_NamespacedRecord] = []
        seen: set[str] = set()
        for layer_index, namespace in enumerate(self._layers(scope)):
            for item in self._items(namespace):
                if item.key not in seen:
                    seen.add(item.key)
                    records.append((item, MemoryRecord.from_item(item), layer_index))
        return records

    def _project_facts(self, scope: Scope) -> list[Fact]:
        if scope.workspace is None:
            return []
        from ziro.memory.project_memory import read_facts

        return read_facts(Path(scope.workspace), inherit=self.cfg.inherit_from_parent)

    @staticmethod
    def _project_time(scope: Scope, fact: Fact) -> datetime:
        from ziro.core.paths import memory_layers
        from ziro.memory.project_memory import _slug

        path = memory_layers(Path(scope.workspace or "."))[fact.layer] / f"{_slug(fact.name)}.md"
        try:
            return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        except OSError:
            return datetime.now(timezone.utc)

    def _project_item(self, scope: Scope, fact: Fact) -> MemoryItem:
        modified = self._project_time(scope, fact)
        return MemoryItem(
            id=qualify("project", fact.name),
            scope=scope,
            title=fact.name,
            description=fact.description,
            body=fact.body,
            type=fact.type,
            salience=0.5,
            created_at=modified,
            updated_at=modified,
            origin="agent",
        )

    @staticmethod
    def _entry(scope: Scope, record: MemoryRecord) -> MemoryEntry:
        return MemoryEntry(
            id=qualify(scope.kind, record.id),
            scope=scope,
            title=record.title or record.content[:80],
            description=record.description or record.content[:200],
        )

    @staticmethod
    def _datetime(value: str) -> datetime:
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return datetime.now(timezone.utc)

    def _item(self, scope: Scope, record: MemoryRecord) -> MemoryItem:
        origin: Origin = "agent"
        if record.source == "extractor":
            origin = "extractor"
        elif record.source == "import":
            origin = "import"
        return MemoryItem(
            id=qualify(scope.kind, record.id),
            scope=scope,
            title=record.title or record.content[:80],
            description=record.description or record.content[:200],
            body=record.content,
            type=record.type,
            salience=record.salience,
            created_at=self._datetime(record.created_at),
            updated_at=self._datetime(record.updated_at),
            origin=origin,
        )

    def index_sync(self, scopes: list[Scope], budget_tokens: int) -> MemoryIndex:
        candidates: list[list[MemoryEntry]] = []
        for scope in scopes:
            if scope.kind == "project":
                candidates.append(
                    [
                        MemoryEntry(qualify("project", fact.name), scope, fact.name, fact.description)
                        for fact in self._project_facts(scope)[: self.cfg.top_n]
                    ]
                )
                continue
            ranked = [
                (record, layer)
                for _, record, layer in self._scope_records(scope)
                if record.superseded_by is None
            ]
            memory = MemoryStore(self.store, self.cfg, scope.user_id, scope.id)
            ranked.sort(key=lambda pair: memory._rank(pair[0]), reverse=True)
            candidates.append([self._entry(scope, record) for record, _ in ranked[: self.cfg.top_n]])

        entries: list[MemoryEntry] = []
        cost = 0
        positions = [0] * len(candidates)
        stopped = [False] * len(candidates)
        while True:
            advanced = False
            for index, rows in enumerate(candidates):
                if stopped[index] or positions[index] >= len(rows):
                    continue
                entry = rows[positions[index]]
                entry_cost = len(render_entry(entry)) // 4 + 1
                if cost + entry_cost <= budget_tokens:
                    entries.append(entry)
                    cost += entry_cost
                else:
                    stopped[index] = True
                positions[index] += 1
                advanced = True
            if not advanced:
                break
        rendered = "\n".join(render_entry(entry) for entry in entries)
        return MemoryIndex(entries, hashlib.sha1(rendered.encode()).hexdigest())

    def search_sync(self, scopes: list[Scope], query: str, k: int) -> list[MemoryHit]:
        hits: list[tuple[int, MemoryHit]] = []
        for scope in scopes:
            if scope.kind == "project":
                words = query.lower().split()
                for fact in self._project_facts(scope):
                    searchable = f"{fact.name} {fact.description} {fact.body}".lower()
                    score = sum(word in searchable for word in words) / len(words) if words else 0.0
                    if score:
                        entry = MemoryEntry(qualify("project", fact.name), scope, fact.name, fact.description)
                        hits.append((0, MemoryHit(entry, fact.body[:200], score)))
                continue
            seen: set[str] = set()
            for layer_index, namespace in enumerate(self._layers(scope)):
                layer_hits: list[tuple[Item, float]]
                if getattr(self.store, "index_config", None) is not None:
                    items = [
                        item
                        for item in self.store.search(namespace, query=query, limit=k)
                        if item.namespace == namespace
                    ]
                    layer_hits = [(item, float(getattr(item, "score", None) or 0.0)) for item in items]
                else:
                    query_words = query.lower().split()
                    layer_hits = []
                    for item in self._items(namespace):
                        value = item.value
                        searchable = " ".join(
                            str(value.get(key) or "") for key in ("title", "description", "content")
                        ).lower()
                        score = sum(word in searchable for word in query_words) / len(query_words) if query_words else 0.0
                        if score:
                            layer_hits.append((item, score))
                for item, score in layer_hits:
                    if item.key in seen:
                        continue
                    seen.add(item.key)
                    record = MemoryRecord.from_item(item)
                    if record.superseded_by is None:
                        entry = self._entry(scope, record)
                        hits.append((layer_index, MemoryHit(entry, record.content[:200], score)))
        hits.sort(key=lambda pair: pair[1].score, reverse=True)
        return [hit for _, hit in hits[:k]]

    def get_sync(self, scope: Scope, id: str) -> MemoryItem | None:
        parsed = split_id(id)
        if parsed is None or parsed[0] != scope.kind:
            return None
        if scope.kind == "project":
            return next((self._project_item(scope, fact) for fact in self._project_facts(scope) if fact.name == parsed[1]), None)
        key = parsed[1]
        for namespace in self._layers(scope):
            item = self.store.get(namespace, key)
            if item is not None:
                record = MemoryRecord.from_item(item)
                return self._item(scope, record) if record.superseded_by is None else None
        return None

    def save_sync(self, scope: Scope, draft: MemoryDraft, *, origin: Origin) -> SaveResult:
        if not draft.body.strip():
            return Rejected("empty")
        name = draft.name
        if scope.kind == "project" and not name:
            from ziro.memory.project_memory import _slug

            name = _slug(draft.body.strip().split("\n", 1)[0])[:40]
        # Every write path validates, whatever the caller did before.
        rejection = validate_draft(replace(draft, name=name), max_body_chars=self.cfg.max_body_chars)
        if rejection is not None:
            return Rejected(rejection)
        if scope.kind == "project":
            if scope.workspace is None or name is None:
                return Rejected("workspace unavailable")
            from ziro.memory.project_memory import write_fact

            write_fact(
                name,
                draft.description,
                draft.body,
                draft.type or "convention",
                workspace=Path(scope.workspace),
            )
            return Accepted(qualify("project", name))
        layers = self._layers(scope)
        record = MemoryRecord(
            id=str(uuid.uuid4()),
            content=draft.body.strip(),
            source=origin,
            title=draft.title,
            description=draft.description,
            type=draft.type,
        )
        record_id, merged = MemoryStore(
            self.store, self.cfg, scope.user_id, scope.id, namespace=layers[0]
        ).upsert_record(record)
        qualified_id = qualify(scope.kind, record_id)
        return Merged(qualified_id) if merged else Accepted(qualified_id)

    def forget_sync(self, scope: Scope, id: str) -> bool:
        parsed = split_id(id)
        if parsed is None or parsed[0] != scope.kind:
            return False
        if scope.kind == "project":
            from ziro.memory.project_memory import forget_fact

            fact = next((fact for fact in self._project_facts(scope) if fact.name == parsed[1]), None)
            return fact is not None and fact.layer == 0 and forget_fact(fact.name, Path(scope.workspace or "."))
        for layer_index, namespace in enumerate(self._layers(scope)):
            item = self.store.get(namespace, parsed[1])
            if item is None:
                continue
            if scope.kind == "agent" and scope.workspace is not None:
                keys = agent_layers(scope, self.cfg)
                if layer_index == 1 and len(keys) > 2:
                    return False
            self.store.delete(item.namespace, item.key)
            return True
        return False

    def layer_of(self, scope: Scope, id: str) -> Layer | None:
        parsed = split_id(id)
        if parsed is None or parsed[0] != scope.kind:
            return None
        if scope.kind == "project":
            fact = next((fact for fact in self._project_facts(scope) if fact.name == parsed[1]), None)
            if fact is not None:
                return "own" if fact.layer == 0 else "inherited"
            return None
        layers = self._layers(scope)
        for index, namespace in enumerate(layers):
            if self.store.get(namespace, parsed[1]) is not None:
                if scope.kind == "agent" and scope.workspace is not None:
                    if index == len(layers) - 1:
                        return "legacy"
                    if index > 0:
                        return "inherited"
                return "own"
        return None

    def active_count(self, scope: Scope) -> int:
        layers = self._layers(scope)
        if not layers:
            return 0
        return sum(record.superseded_by is None for _, record, _ in self._records_in_layer(layers[0]))

    def _records_in_layer(self, namespace: tuple[str, ...]) -> list[_NamespacedRecord]:
        return [(item, MemoryRecord.from_item(item), 0) for item in self._items(namespace)]

    def _vetted(self, records: list[MemoryRecord], before: dict[str, str]) -> list[MemoryRecord]:
        """Revert any reflector rewrite of a record body that fails validation."""
        for record in records:
            original = before.get(record.id)
            if original is None or record.content == original:
                continue
            draft = MemoryDraft("", "", record.content if isinstance(record.content, str) else "")
            reason = validate_draft(draft, max_body_chars=self.cfg.max_body_chars)
            if reason is not None:
                logger.warning("memory maintenance: reverted rewrite of {} ({})", record.id, reason)
                record.content = original
        return records

    def maintain_sync(self, scopes: list[Scope]) -> None:
        if self.reflector is None:
            return
        for scope in scopes:
            if scope.kind != "agent":
                continue
            layers = self._layers(scope)
            if not layers:
                continue
            memory = MemoryStore(self.store, self.cfg, scope.user_id, scope.id, namespace=layers[0])
            try:
                read = {item.key: dict(item.value) for item in self._items(layers[0])}
                records = memory.all_records()
                before = {record.id: record.content for record in records}  # the reflector mutates in place
                consolidated = self._vetted(self.reflector(records), before)
                # The reflector is a slow model call beside a live session. Its records build on each other
                # (a merge hides one and rewrites another), so a set the user changed meanwhile is dropped
                # whole: writing it would bring back a forgotten note. The next pass starts from the new set.
                now = {item.key: item.value for item in self._items(layers[0])}
                if any(now.get(id_) != value for id_, value in read.items()):
                    logger.info("memory maintenance: the records changed meanwhile, result dropped")
                    continue
                memory.apply_reflection(consolidated)
            except Exception as exc:  # noqa: BLE001
                logger.warning("memory maintenance failed: {}", exc)

    async def index(self, scopes: list[Scope], budget_tokens: int) -> MemoryIndex:
        return await asyncio.to_thread(self.index_sync, scopes, budget_tokens)

    async def search(self, scopes: list[Scope], query: str, k: int) -> list[MemoryHit]:
        return await asyncio.to_thread(self.search_sync, scopes, query, k)

    async def get(self, scope: Scope, id: str) -> MemoryItem | None:
        return await asyncio.to_thread(self.get_sync, scope, id)

    async def save(self, scope: Scope, draft: MemoryDraft, *, origin: Origin) -> SaveResult:
        return await asyncio.to_thread(self.save_sync, scope, draft, origin=origin)

    async def forget(self, scope: Scope, id: str) -> bool:
        return await asyncio.to_thread(self.forget_sync, scope, id)

    async def maintain(self, scopes: list[Scope]) -> None:
        await asyncio.to_thread(self.maintain_sync, scopes)


def memory_provider_for(
    profile: ProfileLike, store: BaseStore, *, reflector: ReflectFn | None = None
) -> MemoryProvider:
    """The profile's memory provider: a spec-driven host provider when it has
    one (C3), else the store-backed default provider."""
    from ziro.profiles.spec_profile import SpecProfile

    if isinstance(profile, SpecProfile):
        host = profile.host_memory_provider
        if host is not None:
            return host
    return ZiroMemoryProvider(store, profile.load_memory_config(), reflector=reflector)


__all__ = ["ZiroMemoryProvider", "agent_layers", "memory_provider_for"]
