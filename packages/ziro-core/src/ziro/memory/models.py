"""Structured memory record + per-agent memory policy config.

The store value graduates from ``{"content": str}`` to a structured, JSON-
serializable record that round-trips unchanged through both ``SqliteStore`` (dev)
and ``PostgresStore`` (prod). Two invariants keep this safe:

- ``superseded_by`` is a soft-delete tombstone, never a hard delete — a stale or
  contradicted record is *marked* (pointing at the winner) but kept as an audit
  trail. ``load`` skips tombstones; actual deletion is a later, gated step.
- The only embedded field is ``content`` — salience/timestamps/tombstones are
  metadata the embedding never sees, so re-ranking costs no re-embedding.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from langgraph.store.base import Item

from pydantic import BaseModel, Field, model_validator

from ziro.memory.provider import ScopeKind


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class MemoryRecord:
    id: str
    content: str
    salience: float = 0.5
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    hits: int = 1
    superseded_by: str | None = None
    source: str = "tool"  # "tool" | "reflection" | "compaction"
    title: str | None = None
    description: str | None = None
    type: str | None = None

    def to_value(self) -> dict[str, Any]:
        """Store value — flat & JSON-serializable for Sqlite/Postgres parity."""
        return {
            "content": self.content,
            "salience": self.salience,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "hits": self.hits,
            "superseded_by": self.superseded_by,
            "source": self.source,
            "title": self.title,
            "description": self.description,
            "type": self.type,
        }

    @classmethod
    def from_item(cls, item: Item) -> "MemoryRecord":
        """Build a record from a store item, tolerating the legacy plain-string shape.

        Legacy records were ``{"content": str}`` only — every other field falls
        back to a sane default so old memories keep loading after the upgrade.
        """
        v = item.value
        now = _now()
        source_value: object = v.get("source")
        source = source_value if isinstance(source_value, str) and source_value in ("agent", "extractor", "import") else "agent"
        return cls(
            id=item.key,
            content=v["content"],
            salience=v.get("salience", 0.5),
            created_at=v.get("created_at", now),
            updated_at=v.get("updated_at", now),
            hits=v.get("hits", 1),
            superseded_by=v.get("superseded_by"),
            source=source,
            title=v.get("title"),
            description=v.get("description"),
            type=v.get("type"),
        )


class MemoryConfig(BaseModel):
    """Per-agent memory policy — loaded from ``memory_policy.yaml``."""

    enabled: bool = True  # master flag: off → today's blind-append behavior

    # --- Read-side ranking ---
    top_n: int = 12  # max records injected into the prompt
    recency_half_life_days: float = 30.0  # recency weight half-life
    salience_weight: float = 0.6  # score = w*salience + (1-w)*recency

    # --- Dedup-on-write ---
    dedup_threshold: float = 0.88  # cosine sim >= this → merge instead of append
    dedup_search_k: int = 5  # nearest neighbours to inspect on upsert

    # --- Reflection cadence (gate the LLM cost) ---
    reflect_every_k: int = 6  # run reflection at most every K turns
    reflect_record_threshold: int = 20  # ...or whenever active records exceed this
    reflect_model: str | None = None  # null → reuse agent model; allow cheaper/faster
    reflect_max_tokens: int = 1024
    hard_prune: bool = False  # Phase 4: actually delete tombstones (default OFF)

    extract: bool = Field(default=False, description="Extract durable facts from completed turns.")
    extract_every_k: int = Field(default=3, description="Run memory extraction every this many turns.")
    extract_model: ModelRef | None = Field(
        default=None, description="Provider and model pair for extraction, or the agent model when unset."
    )
    scopes: list[ScopeKind] | None = Field(default=None, description="Memory scopes available to this agent.")
    write_scopes: list[ScopeKind] | None = Field(
        default=None, description="Memory scopes this agent may write, using the built-in defaults when unset."
    )
    max_body_chars: int = Field(default=4000, description="Maximum characters in a saved memory body.")

    # --- Project memory (file-based, per-project, ~/.ziro/projects/<key>/memory) ---
    project_memory_enabled: bool = True  # SpecProfile forces False for the SDK (D8)
    max_index_tokens: int = 2000  # cap on the injected name — description index
    inherit_from_parent: bool = True  # a worktree reads its main repo's memory too

    @model_validator(mode="after")
    def _check(self) -> "MemoryConfig":
        if not 0.0 <= self.dedup_threshold <= 1.0:
            raise ValueError("dedup_threshold must be in [0,1]")
        if not 0.0 <= self.salience_weight <= 1.0:
            raise ValueError("salience_weight must be in [0,1]")
        if self.top_n < 1:
            raise ValueError("top_n must be >= 1")
        if self.reflect_every_k < 1:
            raise ValueError("reflect_every_k must be >= 1")
        if self.extract_every_k < 1:
            raise ValueError("extract_every_k must be >= 1")
        if self.max_index_tokens < 1:
            raise ValueError("max_index_tokens must be >= 1")
        if self.max_body_chars < 1:
            raise ValueError("max_body_chars must be >= 1")
        return self


class ModelRef(BaseModel):
    provider: str | None = None
    model: str
