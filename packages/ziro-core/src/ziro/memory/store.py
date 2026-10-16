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

import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from langchain_core.embeddings import Embeddings
from langgraph.store.base import BaseStore
from loguru import logger

from ziro.core import config
from ziro.memory.models import MemoryConfig, MemoryRecord


class _LazyEmbeddings(Embeddings):
    """F24: defers embedding-model resolution until the first embed call, so opening
    the store never blocks on the ~16 s load. Resolution goes through
    ``get_embeddings()`` → the provider's blocking-until-ready ``get()``, so the first
    memory put/search gets the REAL model (waiting if the warm is still in flight) —
    never a degraded vector. Raises only on permanent failure, which the semantic
    branch of ``_find_near_duplicate`` catches and degrades to substring dedup."""

    def _model(self) -> Embeddings:
        from ziro.core.config import get_embeddings

        model = get_embeddings()
        if model is None:  # permanent failure (FAILED) → signal "no semantic index"
            raise RuntimeError("embeddings unavailable")
        return model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._model().embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._model().embed_query(text)


def _build_index() -> dict | None:
    """Index config for native semantic search; None if embeddings are permanently
    unavailable (substring dedup then applies).

    F24: uses a lazy embedder so store-open never blocks; ``dims`` is static (384 =
    HuggingFace all-MiniLM-L6-v2), so no model is needed here. A ``FAILED`` provider
    (forced-offline + uncached) skips the index up front; a transient warmup does
    not — the first embed call simply waits for the model.
    """
    try:
        from ziro.core.embeddings import EmbState, get_provider

        if get_provider().state is EmbState.FAILED:
            return None
        return {"dims": 384, "embed": _LazyEmbeddings(), "fields": ["content"]}
    except Exception as exc:  # noqa: BLE001
        logger.warning("memory index unavailable; degrading to substring dedup: {}", exc)
        return None


@contextmanager
def get_store():
    index = _build_index()
    if config.use_production():
        from langgraph.store.postgres import PostgresStore

        database_url = config.get_database_url()
        # The retry `except` must wrap ONLY store.setup() (the index build),
        # never the `yield` — else an exception thrown into the store at
        # teardown (a turn timeout/cancel) is swallowed and the generator
        # yields a second time → RuntimeError("generator didn't stop after
        # throw()"), masking the real error and crashing session teardown.
        with PostgresStore.from_conn_string(database_url, index=index) as store:
            try:
                store.setup()
            except Exception as exc:  # noqa: BLE001 — index build can fail; retry plain
                if index is None:
                    raise
                logger.warning("postgres index setup failed; retrying without index: {}", exc)
            else:
                yield store
                return
        with PostgresStore.from_conn_string(database_url) as store:
            store.setup()
            yield store
    else:
        from langgraph.store.sqlite import SqliteStore
        from ziro.core.paths import resolve_user_data_dir

        # Memories are per-user — keyed by user_id, they follow the user across
        # projects, so they live under ~/.ziro (never inside a repo).
        user_dir = resolve_user_data_dir()
        user_dir.mkdir(parents=True, exist_ok=True)
        db_path = str(user_dir / "memories.db")
        # Retry `except` wraps ONLY setup(), never the `yield` — see the
        # postgres branch above for why (thrown-in teardown exception must
        # propagate, not trigger a second yield).
        with SqliteStore.from_conn_string(db_path, index=index) as store:
            try:
                store.setup()
            except Exception as exc:  # noqa: BLE001 — sqlite-vec may be absent; retry plain
                if index is None:
                    raise
                logger.warning("sqlite index setup failed; retrying without index: {}", exc)
            else:
                yield store
                return
        with SqliteStore.from_conn_string(db_path) as store:
            store.setup()
            yield store


# Guards the dedup search-then-write in ``MemoryStore.upsert`` against concurrent
# writers in the same process (parallel save_memory tool calls within one turn).
_UPSERT_LOCK = threading.Lock()


class MemoryStore:
    """Dedup-on-write + ranked read over the ``("memory", user_id, agent_id)`` namespace."""

    def __init__(
        self,
        store: BaseStore,
        cfg: MemoryConfig,
        user_id: str,
        agent_id: str = "default",
        *,
        namespace: tuple[str, ...] | None = None,
    ):
        self._store = store
        self._cfg = cfg
        self._ns = namespace if namespace is not None else ("memory", user_id, agent_id)
        # True iff the store was built with a vector index (semantic dedup available).
        self._semantic = getattr(store, "index_config", None) is not None

    @property
    def namespace(self) -> tuple[str, ...]:
        return self._ns

    def upsert(self, content: str, source: str = "tool") -> str:
        content = content.strip()
        if not content:
            return ""
        record_id, _ = self.upsert_record(MemoryRecord(id=str(uuid.uuid4()), content=content, source=source))
        return record_id

    def upsert_record(self, rec_in: MemoryRecord) -> tuple[str, bool]:
        rec_in.content = rec_in.content.strip()
        if not rec_in.content:
            return "", False
        # Serialize the search-then-write: a turn can fire several save_memory
        # calls in parallel (tool fan-out), and without this each one's dedup
        # search runs before any sibling's put commits, so identical facts all
        # miss the duplicate check and append side-by-side copies.
        # ponytail: process-global lock; per-namespace locks if memory-write
        # throughput ever matters. Cross-process writers still race (out of scope).
        with _UPSERT_LOCK:
            dup = self._find_near_duplicate(rec_in.content)
            now = datetime.now(timezone.utc).isoformat()
            if dup is not None:
                # Merge: reinforce rather than append a second copy.
                dup.hits += 1
                dup.salience = min(1.0, dup.salience + 0.05)
                dup.updated_at = now
                dup.title = dup.title or rec_in.title
                dup.description = dup.description or rec_in.description
                dup.type = dup.type or rec_in.type
                self._store.put(self._ns, dup.id, dup.to_value())
                return dup.id, True
            rec_in.updated_at = now
            self._store.put(self._ns, rec_in.id, rec_in.to_value())
            return rec_in.id, False

    def _find_near_duplicate(self, content: str) -> MemoryRecord | None:
        if self._semantic:
            try:
                hits = self._store.search(
                    self._ns, query=content, limit=self._cfg.dedup_search_k
                )
            except Exception as exc:  # noqa: BLE001 — F24: late embeddings failure
                # The lazy index raised (provider went FAILED after store-open). Never
                # crash a memory write — degrade to substring dedup for this call.
                logger.warning("semantic dedup unavailable; substring fallback: {}", exc)
            else:
                for h in hits:
                    if getattr(h, "score", 0.0) >= self._cfg.dedup_threshold:
                        rec = MemoryRecord.from_item(h)
                        if rec.superseded_by is None:
                            return rec
                return None
        return self._substring_duplicate(content)

    def _substring_duplicate(self, content: str) -> MemoryRecord | None:
        """No-index fallback: normalized substring containment."""
        needle = content.lower()
        for rec in self.all_records():
            if rec.superseded_by is None and (
                needle in rec.content.lower() or rec.content.lower() in needle
            ):
                return rec
        return None

    def all_records(self) -> list[MemoryRecord]:
        records: list[MemoryRecord] = []
        offset = 0
        while True:
            items = self._store.search(self._ns, limit=100, offset=offset)
            records.extend(MemoryRecord.from_item(item) for item in items if item.namespace == self._ns)
            if len(items) < 100:
                return records
            offset += len(items)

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
