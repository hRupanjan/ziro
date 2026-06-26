"""Long-term memory store: dedup-on-write + ranked read.

The same LangGraph store that persists records also does the near-duplicate
search — ``SqliteStore`` (dev) via sqlite-vec, ``PostgresStore`` (prod) via
pgvector — so one code path carries unchanged dev → prod. ``get_store()`` builds
the store with an ``index=`` config when possible and degrades to substring dedup
when the index can't be built (sqlite-vec missing, embedder offline).

The module-level ``save_memory`` / ``load_memories`` are thin back-compat shims
over ``MemoryStore`` so existing callers keep working.
"""

from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from langgraph.store.base import BaseStore
from loguru import logger

from app.core.config import DATABASE_URL, USE_PRODUCTION
from app.memory.models import MemoryConfig, MemoryRecord


def _build_index() -> dict | None:
    """Index config for native semantic search; None if embeddings unavailable."""
    try:
        from app.core.config import get_embeddings

        # 384 = HuggingFace all-MiniLM-L6-v2 (app/core/config.get_embeddings()).
        return {"dims": 384, "embed": get_embeddings(), "fields": ["content"]}
    except Exception as exc:  # noqa: BLE001
        logger.warning("memory index unavailable; degrading to substring dedup: {}", exc)
        return None


@contextmanager
def get_store():
    index = _build_index()
    if USE_PRODUCTION:
        from langgraph.store.postgres import PostgresStore

        try:
            with PostgresStore.from_conn_string(DATABASE_URL, index=index) as store:
                store.setup()
                yield store
                return
        except Exception as exc:  # noqa: BLE001 — index build can fail; retry plain
            if index is None:
                raise
            logger.warning("postgres index setup failed; retrying without index: {}", exc)
        with PostgresStore.from_conn_string(DATABASE_URL) as store:
            store.setup()
            yield store
    else:
        from langgraph.store.sqlite import SqliteStore

        os.makedirs("./data", exist_ok=True)
        try:
            with SqliteStore.from_conn_string("./data/memories.db", index=index) as store:
                store.setup()
                yield store
                return
        except Exception as exc:  # noqa: BLE001 — sqlite-vec may be absent; retry plain
            if index is None:
                raise
            logger.warning("sqlite index setup failed; retrying without index: {}", exc)
        with SqliteStore.from_conn_string("./data/memories.db") as store:
            store.setup()
            yield store


class MemoryStore:
    """Dedup-on-write + ranked read over the ``("memory", user_id, agent_id)`` namespace."""

    def __init__(self, store: BaseStore, cfg: MemoryConfig, user_id: str, agent_id: str = "default"):
        self._store = store
        self._cfg = cfg
        self._ns = ("memory", user_id, agent_id)
        # True iff the store was built with a vector index (semantic dedup available).
        self._semantic = getattr(store, "index_config", None) is not None

    def upsert(self, content: str, source: str = "tool") -> str:
        content = content.strip()
        if not content:
            return ""
        dup = self._find_near_duplicate(content)
        now = datetime.now(timezone.utc).isoformat()
        if dup is not None:
            # Merge: reinforce rather than append a second copy.
            dup.hits += 1
            dup.salience = min(1.0, dup.salience + 0.05)
            dup.updated_at = now
            self._store.put(self._ns, dup.id, dup.to_value())
            return dup.id
        rec = MemoryRecord(id=str(uuid.uuid4()), content=content, source=source)
        self._store.put(self._ns, rec.id, rec.to_value())
        return rec.id

    def _find_near_duplicate(self, content: str) -> MemoryRecord | None:
        if self._semantic:
            hits = self._store.search(
                self._ns, query=content, limit=self._cfg.dedup_search_k
            )
            for h in hits:
                if getattr(h, "score", 0.0) >= self._cfg.dedup_threshold:
                    rec = MemoryRecord.from_item(h)
                    if rec.superseded_by is None:
                        return rec
            return None
        # Fallback (no index): normalized substring containment.
        needle = content.lower()
        for rec in self.all_records():
            if rec.superseded_by is None and (
                needle in rec.content.lower() or rec.content.lower() in needle
            ):
                return rec
        return None

    def all_records(self) -> list[MemoryRecord]:
        return [MemoryRecord.from_item(i) for i in self._store.search(self._ns)]

    def load(self, top_n: int | None = None) -> list[str]:
        top_n = top_n or self._cfg.top_n
        active = [r for r in self.all_records() if r.superseded_by is None]
        active.sort(key=self._rank, reverse=True)
        return [r.content for r in active[:top_n]]

    def _rank(self, rec: MemoryRecord) -> float:
        try:
            age_days = (
                datetime.now(timezone.utc) - datetime.fromisoformat(rec.updated_at)
            ).days
        except Exception:  # noqa: BLE001
            age_days = 0
        recency = 0.5 ** (age_days / max(1e-6, self._cfg.recency_half_life_days))
        w = self._cfg.salience_weight
        return w * rec.salience + (1 - w) * recency

    def apply_reflection(self, records: list[MemoryRecord]) -> None:
        """Persist the reflection pass's consolidated record set (write-back)."""
        for rec in records:
            self._store.put(self._ns, rec.id, rec.to_value())


def save_memory(
    store: BaseStore,
    user_id: str,
    content: str,
    agent_id: str = "default",
    cfg: MemoryConfig | None = None,
) -> None:
    """Back-compat shim → ``MemoryStore.upsert`` (dedup-on-write)."""
    MemoryStore(store, cfg or MemoryConfig(), user_id, agent_id).upsert(content)


def load_memories(
    store: BaseStore,
    user_id: str,
    agent_id: str = "default",
    top_n: int | None = None,
    cfg: MemoryConfig | None = None,
) -> list[str]:
    """Back-compat shim → ranked ``MemoryStore.load`` (top-N by salience x recency)."""
    return MemoryStore(store, cfg or MemoryConfig(), user_id, agent_id).load(top_n)


__all__ = ["get_store", "MemoryStore", "save_memory", "load_memories"]
