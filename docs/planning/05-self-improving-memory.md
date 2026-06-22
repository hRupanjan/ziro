# Self-Improving Memory Plan

> Track C · Wave 1 · Size L · Hard deps: none (soft: [01 Hooks Framework](01-hooks-framework.md))

## Context

Long-term memory today is **append-only and unranked**. The whole subsystem is two
thin functions over the LangGraph store ([`app/memory/store.py`](../../app/memory/store.py)):

```python
# app/memory/store.py (today)
def save_memory(store, user_id, content, agent_id="default") -> None:
    store.put(("memory", user_id, agent_id), str(uuid.uuid4()), {"content": content})

def load_memories(store, user_id, agent_id="default") -> list[str]:
    items = store.search(("memory", user_id, agent_id))
    return [item.value["content"] for item in items]
```

Every `save_memory` blindly mints a new UUID-keyed record. `load_memories` returns
**every** record, in arbitrary store order, and the agent node joins them verbatim
into the system prompt ([`app/graph/nodes.py:104-105`](../../app/graph/nodes.py),
injected at [`nodes.py:112-124`](../../app/graph/nodes.py)):

```python
# app/graph/nodes.py:104-105
memories = load_memories(store, user_id, agent_id)
memory_str = ("- " + "\n- ".join(memories)) if memories else "None yet."
```

The `save_memory` tool ([`nodes.py:307-319`](../../app/graph/nodes.py)) is a direct
passthrough to the blind-append function. Three failure modes follow over a long
relationship with a user:

1. **Duplication** — "User is vegetarian" saved on turn 3, turn 40, turn 88 →
   three near-identical bullets crowding the prompt.
2. **Staleness / contradiction** — "User lives in Berlin" then later "User moved
   to Lisbon" coexist; the model sees both and cannot tell which is current.
3. **Unbounded, unranked injection** — the block grows monotonically; trivial
   facts dilute load-bearing ones, and on a model with a tight window this block
   competes for the same budget compaction is fighting to protect.

This plan moves from append-only to a memory that **deduplicates on write,
consolidates / supersedes / prunes via a periodic reflection pass, and injects the
top-N by salience and recency** — raising the precision of the `Long-term memories`
block without growing it. It is the long-term-memory analogue of what
[chat-compression.md](../chat-compression.md) does for conversational history: both
fight context bloat, on different planes. Compaction condenses the *messages*;
this condenses the *facts*.

### The enabling observation

The LangGraph store the codebase already uses (`SqliteStore` dev / `PostgresStore`
prod, see [`store.py:9-22`](../../app/memory/store.py)) has **native vector search
built in**. Both backends accept an `index` config at construction and then support
semantic `search(namespace, query=...)`:

```python
# langgraph.store.sqlite / langgraph.store.postgres — both honor this
store = SqliteStore.from_conn_string(path, index={
    "dims": 384,
    "embed": get_embeddings(),          # HuggingFace all-MiniLM-L6-v2, 384-dim
    "fields": ["content"],              # which value fields to embed
})
...
hits = store.search(("memory", uid, aid), query="user dietary preference", limit=5)
# hits[].score is the cosine similarity
```

So we do **not** need a parallel FAISS/PGVector collection for memory dedup — the
same store that persists the record also does the near-duplicate search, on **both**
deployment backends, through one code path. This is the key simplification and the
reason the feature carries unchanged dev → prod.

## Key Abstraction(s)

### `MemoryRecord` — the structured value

The store value graduates from `{"content": str}` to a structured, JSON-serializable
record (so it round-trips through both SqliteStore and PostgresStore unchanged):

```python
@dataclass
class MemoryRecord:
    id: str                 # store key (uuid4); stable across updates
    content: str            # the fact text (the only embedded field)
    salience: float = 0.5   # [0,1] importance; reflection re-ranks
    created_at: str         # ISO-8601 UTC, set on first write
    updated_at: str         # ISO-8601 UTC, bumped on merge/supersede
    hits: int = 1           # times reinforced (dedup merge increments)
    superseded_by: str | None = None   # id of the record that replaced this one
    source: str = "tool"    # "tool" | "reflection" | "compaction"
```

Two invariants make this safe:

- **`superseded_by` is a soft-delete tombstone, never a hard delete.** A record the
  reflection pass deems stale or contradicted is *marked* (its `superseded_by` points
  at the winner) but kept in the store as an audit trail. `load_memories` simply skips
  records with `superseded_by != None`. Pruning (actual `store.delete`) is a separate,
  later, conservative step — never on the first pass (Risk: over-aggressive pruning).
- **The embedded field is exactly `content`.** Salience, timestamps, and tombstones
  are metadata the embedding never sees, so re-ranking and superseding cost no
  re-embedding.

### `MemoryStore` — dedup-on-write + ranked read

A thin object wrapping the raw LangGraph store, keyed in the **same**
`("memory", user_id, agent_id)` namespace as today (so memory isolation per
[CLAUDE.md](../../CLAUDE.md) is preserved). It owns three operations:

```
upsert(content)   →  embed via store, search near-duplicates,
                     merge (bump hits/salience/updated_at) OR append new record
load(top_n)       →  active records (superseded_by is None), ranked by
                     salience*recency, capped at top_n
all_records()     →  every record incl. tombstones (reflection input)
```

`save_memory` calls `upsert`; the agent node calls `load(top_n)`; the reflection
node reads `all_records()` and writes back consolidated records.

### `make_reflect_memory_node` — the periodic consolidation pass

A LangGraph node, mirroring
[`make_compaction_node`](../../app/compaction/node.py) /
[`make_summarizer`](../../app/compaction/summarizer.py) factory style, that runs
**after** the agent produces its reply (post-turn). It is **gated** (every K turns,
or when the active record count exceeds a threshold) so the extra LLM round-trip is
rare. It uses a **clean, tool-free LLM** — exactly the
[`get_summary_llm`](../../app/core/config.py) pattern — to:

1. consolidate duplicate/overlapping active records into canonical statements,
2. mark contradicted/stale records `superseded_by` the winner,
3. assign a `salience` to each surviving record.

The reflection LLM never deletes; it only rewrites the structured record set.

## Architecture (graph)

One new node, `reflect_memory`, inserted on the **terminal edge of a turn** — after
the agent's final answer is produced, before `END`. Topology is otherwise unchanged;
the dedup-on-write path is entirely inside the `save_memory` tool and needs no graph
change.

```
                        ┌─────────────── dedup-on-write (no graph change) ──────────────┐
                        │  save_memory tool → MemoryStore.upsert():                      │
                        │     embed content → store.search(query=content) →             │
                        │     near-dup? merge : append new MemoryRecord                  │
                        └───────────────────────────────────────────────────────────────┘

START → input_guard ─[allowed]─► (compaction) ─► agent ─[tool_calls?]─► tools ─► agent
              │                                     │
              │                                     └──[done]──► (output_guard) ─► reflect_memory ─► END
              └─[blocked]──────────────────────────────────────────────────────────────────────────► END
```

- **`reflect_memory` node** runs once per completed turn, on the path to `END`. It is
  a near-free no-op on most turns: it reads a per-thread turn counter (or active-record
  count) and only fires the consolidation LLM every `reflect_every_k` turns / over
  `reflect_record_threshold` records. When it does fire, it reads `all_records()`,
  runs the reflection LLM, and writes the consolidated record set back to the store.
  It returns a small state delta (`{"reflect_turn_count": n+1}`) and **never** touches
  `messages`, so it cannot orphan a tool cycle or alter the user-visible reply.
- **`agent` node** changes by one line: `load_memories(...)` → `load_memories(..., top_n=...)`
  so the injected block is ranked and bounded (the call site stays
  [`nodes.py:104`](../../app/graph/nodes.py); only the function gains a `top_n` arg
  with a default, so the change is additive).

**Why post-turn, not pre-turn or inside the agent↔tools loop.** Reflection needs the
*completed* turn to exist before it consolidates (a fact the user just stated should
already be in the store via `save_memory` before we reflect). Running it on the
agent↔tools loop would re-run it on every tool round-trip; running it pre-turn would
reflect on stale state. The terminal edge fires exactly once per user turn and never
on a partial cycle.

**Graph wires the terminal edge in two places** — symmetric with the compaction wiring
([`graph.py:283-289`](../../app/graph/graph.py)). Today the terminal edges are:

```python
# graph.py:283-289 (today)
if policies.enable_output_guard:
    graph.add_node("output_guard", make_output_guard_node(evaluator))
    graph.add_edge("output_guard", END)          # ← becomes output_guard → reflect_memory
    graph.add_edge("reply_fallback", "output_guard")
else:
    graph.add_edge("reply_fallback", END)        # ← and the no-guard branch
# plus the agent router's `final = END` path (graph.py:135) and reply_fallback path
```

When reflection is enabled, every edge that currently terminates at `END` for a
**genuine assistant reply** is redirected to `reflect_memory`, and `reflect_memory`
edges to `END`. This is the *one append, coordinated with Track B* the
[planning README](README.md) calls out: a single inserted node, no rewire of the
existing agent/tools/guardrail edges. (`__guardrail_blocked__ → END` and the
empty-reply→`reply_fallback`→`END` paths are left alone — a blocked input or a blank
fallback produced nothing worth reflecting on; reflection only sits behind real
replies.)

## State changes — `app/graph/state.py`

One additive scalar field, batched through the shared `state.py` coordination point
(planning README: plans 05/06/08/09 all add fields — one owner appends, custom-merge
fields follow the `active_tools` / `_merge_unique` precedent at
[`state.py:20-33`](../../app/graph/state.py)):

```python
class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    guardrail_blocked: bool
    guardrail_reason: str
    guardrail_category: str
    active_tools: Annotated[list[str], _merge_unique]
    running_summary: str
    last_compaction_index: int
    # NEW (Self-Improving Memory):
    reflect_turn_count: int   # last-write-wins scalar; gates the reflection pass cadence
```

`reflect_turn_count` is a plain int → last-write-wins on a scalar (no reducer) →
JSON-serializable → survives the `SqliteSaver` / `PostgresSaver` checkpoint round-trip,
so the cadence counter is restored on `--thread` resume exactly like
`running_summary`. The memory records themselves live in the **store**, not state, so
they are user-scoped and shared across all that user's threads — correct, since a fact
learned in one thread should be known in the next.

> Coordination note for Track B/D: this is the only `AgentState` field 05 adds. If the
> field batch lands as a single commit, add `reflect_turn_count: int` alongside the
> 06/08 fields; the reducer is the default last-write-wins (no custom merge needed).

## New / changed files

```
app/memory/
  store.py            # CHANGED: MemoryRecord dataclass; get_store() gains index= config;
                      #          MemoryStore class; upsert()/load(top_n)/all_records();
                      #          save_memory()/load_memories() kept as thin back-compat shims
  reflection.py       # NEW: make_reflector(reflect_llm, cfg) -> consolidation runnable
                      #      (mirrors compaction/summarizer.py make_summarizer)
  node.py             # NEW: make_reflect_memory_node(reflector, cfg, store) -> graph node
                      #      (mirrors compaction/node.py make_compaction_node)
  models.py           # NEW: MemoryConfig (pydantic) + MemoryRecord (dataclass)
app/agents/<agent_id>/memory_policy.yaml   # NEW: enabled flag, dedup threshold,
                      #          top_n, salience weights, reflection cadence, reflect model
app/graph/state.py    # CHANGED: + reflect_turn_count
app/graph/nodes.py    # CHANGED: load_memories(..., top_n=cfg.top_n) at the injection site
app/graph/graph.py    # CHANGED: build reflect_memory node + redirect terminal reply edges
app/core/config.py    # CHANGED: load_memory_config(); get_reflection_llm() (mirrors get_summary_llm)
app/core/agent_profiles.py  # CHANGED: AgentProfile.load_memory_config() (per-file fallback)
tests/test_memory.py  # NEW
```

### `app/memory/models.py` — config + record

```python
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pydantic import BaseModel, model_validator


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
    source: str = "tool"   # "tool" | "reflection" | "compaction"

    def to_value(self) -> dict:
        """Store value — flat & JSON-serializable for Sqlite/Postgres parity."""
        return {
            "content": self.content, "salience": self.salience,
            "created_at": self.created_at, "updated_at": self.updated_at,
            "hits": self.hits, "superseded_by": self.superseded_by,
            "source": self.source,
        }

    @classmethod
    def from_item(cls, item) -> "MemoryRecord":
        v = item.value
        return cls(
            id=item.key, content=v["content"],
            salience=v.get("salience", 0.5),
            created_at=v.get("created_at", _now()),
            updated_at=v.get("updated_at", _now()),
            hits=v.get("hits", 1),
            superseded_by=v.get("superseded_by"),
            source=v.get("source", "tool"),
        )


class MemoryConfig(BaseModel):
    """Per-agent memory policy — loaded from memory_policy.yaml."""
    enabled: bool = True                 # master flag: off → today's blind-append behavior

    # --- Read-side ranking ---
    top_n: int = 12                      # max records injected into the prompt
    recency_half_life_days: float = 30.0 # recency weight half-life
    salience_weight: float = 0.6         # blend: score = w*salience + (1-w)*recency

    # --- Dedup-on-write ---
    dedup_threshold: float = 0.88        # cosine sim >= this → merge instead of append
    dedup_search_k: int = 5              # nearest neighbours to inspect on upsert

    # --- Reflection cadence (gate the LLM cost) ---
    reflect_every_k: int = 6             # run reflection at most every K turns
    reflect_record_threshold: int = 20   # ...or whenever active records exceed this
    reflect_model: str | None = None    # null → reuse agent model; allow cheaper/faster
    reflect_max_tokens: int = 1024
    hard_prune: bool = False             # Phase 4: actually delete tombstones (default OFF)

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
        return self
```

### `app/memory/store.py` — index config + `MemoryStore`

The store constructor gains an `index=` config so **both** backends do semantic
search natively. This is the single most important dev↔prod-parity decision:

```python
import os, uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from app.core.config import USE_PRODUCTION, DATABASE_URL, get_embeddings
from app.memory.models import MemoryRecord, MemoryConfig

# 384 = HuggingFace all-MiniLM-L6-v2 (app/core/config.get_embeddings()).
_INDEX = {"dims": 384, "embed": get_embeddings(), "fields": ["content"]}


@contextmanager
def get_store():
    if USE_PRODUCTION:
        from langgraph.store.postgres import PostgresStore
        with PostgresStore.from_conn_string(DATABASE_URL, index=_INDEX) as store:
            store.setup()
            yield store
    else:
        from langgraph.store.sqlite import SqliteStore
        os.makedirs("./data", exist_ok=True)
        with SqliteStore.from_conn_string("./data/memories.db", index=_INDEX) as store:
            store.setup()
            yield store
```

> **Backend search parity & fallback.** `SqliteStore` (dev) and `PostgresStore` (prod)
> both implement `search(namespace, query=..., limit=...)` over the configured index —
> Sqlite uses `sqlite-vec` migrations applied by `store.setup()` when `index` is set;
> Postgres uses pgvector. The returned items carry a `.score` (cosine similarity).
> **If the index can't be built** (e.g. `sqlite-vec` unavailable, embedding model
> offline at startup), `get_store()` retries **without** `index=` and `MemoryStore`
> degrades to **content-substring dedup** (normalized exact/substring match) — never a
> crash. The `enabled: false` master flag is the other escape hatch: it bypasses the
> whole feature and restores today's blind-append `put`/`search`.

```python
class MemoryStore:
    """Dedup-on-write + ranked read over the ("memory", user_id, agent_id) namespace."""

    def __init__(self, store, cfg: MemoryConfig, user_id: str, agent_id: str = "default"):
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
            hits = self._store.search(self._ns, query=content, limit=self._cfg.dedup_search_k)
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
        import math
        from datetime import datetime, timezone
        try:
            age_days = (datetime.now(timezone.utc)
                        - datetime.fromisoformat(rec.updated_at)).days
        except Exception:
            age_days = 0
        recency = 0.5 ** (age_days / max(1e-6, self._cfg.recency_half_life_days))
        w = self._cfg.salience_weight
        return w * rec.salience + (1 - w) * recency

    def apply_reflection(self, records: list[MemoryRecord]) -> None:
        """Persist the reflection pass's consolidated record set (write-back)."""
        for rec in records:
            self._store.put(self._ns, rec.id, rec.to_value())
```

**Back-compat shims** keep the existing module-level API so callers that import
`save_memory` / `load_memories` ([`nodes.py:13-14`](../../app/graph/nodes.py)) keep
working — they now route through `MemoryStore`, with a `cfg` defaulting to library
defaults when none is threaded:

```python
def save_memory(store, user_id, content, agent_id="default", cfg: MemoryConfig | None = None):
    MemoryStore(store, cfg or MemoryConfig(), user_id, agent_id).upsert(content)

def load_memories(store, user_id, agent_id="default", top_n=None,
                  cfg: MemoryConfig | None = None) -> list[str]:
    return MemoryStore(store, cfg or MemoryConfig(), user_id, agent_id).load(top_n)
```

### `app/memory/reflection.py` — consolidation pass (Factory, mirrors summarizer.py)

Mirrors [`compaction/summarizer.py`](../../app/compaction/summarizer.py): a
factory returning a runnable, fed a **clean, tool-free LLM**.

```python
from __future__ import annotations
import json
from collections.abc import Callable

from app.graph.state import extract_text
from app.memory.models import MemoryRecord, MemoryConfig

REFLECT_PROMPT = """\
You are curating a user's long-term memory. Given the current records (each with an
id and the fact text), return a consolidated JSON array. Rules:
- Merge records stating the same fact into ONE canonical record (keep the clearest id).
- If a newer record contradicts an older one, mark the OLDER as superseded_by the newer id.
- Assign each surviving record a salience in [0,1]: 1.0 = load-bearing identity/preference/
  constraint; 0.2 = trivia. Do NOT invent facts. Do NOT delete — only merge/supersede/rank.

Current records (JSON):
{records}

Return ONLY a JSON array of objects: {{"id","content","salience","superseded_by"}}."""

ReflectFn = Callable[[list[MemoryRecord]], list[MemoryRecord]]


def make_reflector(reflect_llm, cfg: MemoryConfig) -> ReflectFn:
    """reflect(records) -> consolidated records. reflect_llm is tool-free/reasoning-off."""

    def reflect(records: list[MemoryRecord]) -> list[MemoryRecord]:
        payload = [{"id": r.id, "content": r.content, "salience": r.salience,
                    "superseded_by": r.superseded_by} for r in records]
        prompt = REFLECT_PROMPT.format(records=json.dumps(payload, ensure_ascii=False))
        resp = reflect_llm.invoke(prompt)
        text = extract_text(getattr(resp, "content", resp)).strip()
        try:
            parsed = json.loads(_strip_fence(text))
        except Exception:
            return records   # parse failure → no-op, keep originals (never lose facts)
        by_id = {r.id: r for r in records}
        for obj in parsed:
            rid = obj.get("id")
            if rid in by_id:
                rec = by_id[rid]
                rec.content = obj.get("content", rec.content)
                rec.salience = float(obj.get("salience", rec.salience))
                rec.superseded_by = obj.get("superseded_by") or rec.superseded_by
                rec.source = "reflection"
        return list(by_id.values())

    return reflect
```

Like the summarizer, this **must** use `get_reflection_llm` (no tools bound, reasoning
off) — a tool-bound LLM could emit tool calls instead of JSON, and the reasoning LLM
adds latency the pass doesn't need.

### `app/memory/node.py` — the post-turn node (mirrors compaction/node.py)

```python
from __future__ import annotations
from collections.abc import Callable
from loguru import logger

from langchain_core.runnables import RunnableConfig
from app.graph.state import AgentState
from app.memory.models import MemoryConfig
from app.memory.reflection import ReflectFn
from app.memory.store import MemoryStore


def make_reflect_memory_node(reflector: ReflectFn | None, cfg: MemoryConfig, store):
    def reflect_memory_node(state: AgentState, config: RunnableConfig) -> dict:
        if not cfg.enabled or reflector is None:
            return {}                                   # master flag off → today's behavior
        count = (state.get("reflect_turn_count", 0) or 0) + 1

        user_id = config["configurable"].get("user_id", "default")
        agent_id = config["configurable"].get("agent_id", "default")
        mem = MemoryStore(store, cfg, user_id, agent_id)
        active = [r for r in mem.all_records() if r.superseded_by is None]

        # Gate: only run the LLM every K turns OR when records pile up.
        due = (count % cfg.reflect_every_k == 0) or (len(active) > cfg.reflect_record_threshold)
        if not due:
            return {"reflect_turn_count": count}        # cheap no-op (count only)

        try:
            consolidated = reflector(mem.all_records())  # incl. tombstones, for stable ids
            mem.apply_reflection(consolidated)
            superseded = sum(1 for r in consolidated if r.superseded_by)
            logger.info("reflect_memory fired turn={} records={} superseded={}",
                        count, len(consolidated), superseded)
        except Exception as exc:                         # never fail the user's turn
            logger.warning("reflect_memory failed; skipping consolidation: {}", exc)

        return {"reflect_turn_count": count}

    return reflect_memory_node
```

Note: the node mutates the **store** (user-scoped, persistent) and returns only the
`reflect_turn_count` state delta. It never returns `messages`, so it can never corrupt
the conversation or the user-visible reply.

### `app/graph/nodes.py` — ranked, bounded injection (one-line change)

At [`nodes.py:104`](../../app/graph/nodes.py) the only change is passing `top_n` (and
the resolved config) so the injected block is ranked and capped:

```python
# nodes.py:104-105 (after)
mem_cfg = profile.load_memory_config()
memories = load_memories(store, user_id, agent_id, top_n=mem_cfg.top_n, cfg=mem_cfg)
memory_str = ("- " + "\n- ".join(memories)) if memories else "None yet."
```

The `save_memory` tool ([`nodes.py:307-319`](../../app/graph/nodes.py)) threads the
same config so writes dedup:

```python
def make_memory_tools(store: BaseStore, mem_cfg: MemoryConfig | None = None) -> list:
    cfg = mem_cfg or MemoryConfig()
    @tool
    def save_memory(content: str, config: Annotated[RunnableConfig, InjectedToolArg]) -> str:
        user_id = config["configurable"].get("user_id", "default")
        agent_id = config["configurable"].get("agent_id", "default")
        _save_memory(store, user_id, content, agent_id, cfg=cfg)   # → MemoryStore.upsert (dedup)
        return f"Saved to memory: {content[:100]}"
    return [save_memory]
```

### `app/core/config.py` — loader + clean LLM (mirrors get_summary_llm)

```python
def load_memory_config(path: str | Path | None = None):
    """Load memory_policy.yaml → MemoryConfig (missing file → library defaults)."""
    from app.memory.models import MemoryConfig
    path = Path(path) if path is not None else Path("memory_policy.yaml")
    if not path.exists():
        return MemoryConfig()
    with path.open() as f:
        return MemoryConfig(**(yaml.safe_load(f) or {}))


def get_reflection_llm(cfg, model: str | None = None):
    """Clean, tool-free LLM for the reflection pass — same shape as get_summary_llm."""
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(
        model=cfg.reflect_model or model or OPENROUTER_MODEL,
        api_key=SecretStr(OPENROUTER_API_KEY),
        base_url=OPENROUTER_BASE_URL,
        max_completion_tokens=cfg.reflect_max_tokens,
        temperature=0.0,
        default_headers={"HTTP-Referer": "DeepAgent", "X-Title": "DeepAgent"},
    )
```

### `app/core/agent_profiles.py` — per-file fallback (mirrors load_compaction_config)

```python
def load_memory_config(self) -> "MemoryConfig":
    return load_memory_config(self._resolve("memory_policy.yaml"))
```

### `app/graph/graph.py` — build the node, redirect terminal reply edges

A `_build_reflect_node` helper mirrors `_build_compaction_node`
([`graph.py:40-96`](../../app/graph/graph.py)):

```python
def _build_reflect_node(profile, store):
    cfg = profile.load_memory_config()
    if not cfg.enabled:
        return None, cfg
    from app.memory.node import make_reflect_memory_node
    from app.memory.reflection import make_reflector
    from app.core.config import OPENROUTER_MODEL, get_reflection_llm
    model = profile.model or OPENROUTER_MODEL
    reflector = make_reflector(get_reflection_llm(cfg, model), cfg)
    return make_reflect_memory_node(reflector, cfg, store), cfg
```

Wiring — the redirect of reply-terminating edges to `reflect_memory`. Compare with
[`graph.py:273-289`](../../app/graph/graph.py):

```python
reflect_node, _mem_cfg = _build_reflect_node(profile, store)
reply_end = "reflect_memory" if reflect_node is not None else END
if reflect_node is not None:
    graph.add_node("reflect_memory", reflect_node)
    graph.add_edge("reflect_memory", END)

# agent router: the `final` reply target becomes reply_end when no output guard.
# (pass reply_end into _make_agent_router so its `final = END` path → reply_end)

if policies.enable_output_guard:
    graph.add_node("output_guard", make_output_guard_node(evaluator))
    graph.add_edge("output_guard", reply_end)        # was: → END
    graph.add_edge("reply_fallback", "output_guard")
else:
    graph.add_edge("reply_fallback", END)            # fallback (no real reply) stays → END
```

Only edges carrying a **genuine assistant reply** are redirected; `__guardrail_blocked__`,
the empty-reply `reply_fallback`, and the input-guard block path keep terminating at
`END`. This is the single coordinated append the planning README mandates.

## Config — `app/agents/<agent_id>/memory_policy.yaml`

```yaml
enabled: true                  # master flag — false fully bypasses (blind-append today)

# Read-side ranking (what gets injected)
top_n: 12                      # max records in the Long-term memories block
recency_half_life_days: 30.0   # recency weight half-life
salience_weight: 0.6           # score = 0.6*salience + 0.4*recency

# Dedup-on-write
dedup_threshold: 0.88          # cosine sim >= this → merge, don't append
dedup_search_k: 5              # nearest neighbours inspected per upsert

# Reflection cadence (gate the LLM cost)
reflect_every_k: 6             # run reflection at most every 6 turns
reflect_record_threshold: 20   # ...or when active records exceed 20
reflect_model: null            # null → reuse agent model; or e.g. google/gemini-2.5-flash-lite
reflect_max_tokens: 1024
hard_prune: false              # Phase 4: actually delete tombstones (default OFF)
```

Loaded via `AgentProfile.load_memory_config()` → `load_memory_config()`, identical
per-file-fallback shape to `load_compaction_config` / `load_policies`
([`agent_profiles.py:84-85`](../../app/core/agent_profiles.py)). The `researcher` agent
can ship a leaner profile (higher `top_n`, lower `reflect_every_k`) the same way it
ships lighter guardrails.

## Integration points (exact references)

| Site | File:line | Change |
|---|---|---|
| Store construction | [`app/memory/store.py:9-22`](../../app/memory/store.py) | add `index=_INDEX` to both `from_conn_string` calls; index fallback |
| Blind append | [`app/memory/store.py:25-26`](../../app/memory/store.py) | route through `MemoryStore.upsert` (dedup) |
| Return-everything read | [`app/memory/store.py:29-31`](../../app/memory/store.py) | route through `MemoryStore.load(top_n)` (ranked) |
| Memory injection | [`app/graph/nodes.py:104-105`](../../app/graph/nodes.py) | pass `top_n=` + `cfg=` |
| `save_memory` tool | [`app/graph/nodes.py:307-319`](../../app/graph/nodes.py) | thread `mem_cfg` into `_save_memory` |
| State field | [`app/graph/state.py:45-54`](../../app/graph/state.py) | + `reflect_turn_count: int` |
| Terminal reply edges | [`app/graph/graph.py:135`, `:273-289`](../../app/graph/graph.py) | redirect real-reply edges to `reflect_memory` |
| Clean-LLM pattern | [`app/core/config.py:93-115`](../../app/core/config.py) (`get_summary_llm`) | mirror as `get_reflection_llm` |
| Config loader | [`app/core/config.py:76-90`](../../app/core/config.py) (`load_compaction_config`) | mirror as `load_memory_config` |
| Profile fallback | [`app/core/agent_profiles.py:84-85`](../../app/core/agent_profiles.py) | add `load_memory_config()` |
| Node/summarizer factories | [`app/compaction/node.py`](../../app/compaction/node.py), [`summarizer.py`](../../app/compaction/summarizer.py) | mirror `make_reflect_memory_node` / `make_reflector` |
| Embeddings | [`app/core/config.py:183-186`](../../app/core/config.py) (`get_embeddings`, 384-dim) | reused as the store index `embed` |

## Dependencies

No new **hard** dependency. The store's native vector search ships with the already-installed
`langgraph` store backends; `get_embeddings()` (HuggingFace `all-MiniLM-L6-v2`, 384-dim)
is already in the stack and indexes documents/skills/tools today. The dev backend's
`index=` may require `sqlite-vec` (pulled in by `langgraph.store.sqlite` when an index
is configured) — if absent, the content-substring fallback keeps the feature working.

- **Soft dep on [01 Hooks Framework](01-hooks-framework.md):** the reflection trigger is a
  textbook `post_turn` hook. Wire the standalone `reflect_memory` node **first** (this plan);
  once Hooks lands, the node body becomes a `post_turn` hook handler and the graph edge is
  removed — a mechanical migration, no behavior change.
- **Coordination with compaction's `extract_facts`** ([compaction `CompactionConfig.extract_facts`](../../app/compaction/models.py)): when compaction mines durable
  facts before dropping a span, it should call `MemoryStore.upsert(..., source="compaction")`
  so those facts flow through the **same dedup path** rather than blind-appending. One write
  path, two producers.

## Risks & mitigations

| Risk | Mitigation |
|---|---|
| **Over-aggressive pruning loses facts** (the headline risk). | **Never hard-delete first.** Reflection only sets `superseded_by` (soft tombstone, kept for audit). `load_memories` skips tombstones; the record survives in the store. Actual `store.delete` is gated behind `hard_prune: false` (Phase 4, off by default). |
| **Reflection cost / latency.** | Gated: fires only every `reflect_every_k` turns or over `reflect_record_threshold` records, on a clean/cheap LLM (`reflect_model` can be a smaller model), and **post-turn** so it never blocks the user-visible reply path before the answer is delivered. Most turns are a count-only no-op. |
| **Bad dedup merge** (two distinct facts collapsed). | Conservative `dedup_threshold: 0.88` (high-confidence merges only); merge *reinforces* (bumps hits/salience) rather than overwriting content — the original text is kept on the surviving record. |
| **Reflection LLM returns malformed JSON.** | Parse failure → no-op, originals retained (`make_reflector` returns input unchanged). The pass can never lose records to a bad response. |
| **Index unavailable on a backend** (sqlite-vec missing / embedder offline). | `get_store()` retries without `index=`; `MemoryStore` falls back to substring dedup. Feature degrades, never crashes. |
| **Embedding-dim drift** (changing the embed model breaks an existing index). | `dims: 384` is pinned to `all-MiniLM-L6-v2`; changing the embedder requires a re-index migration (documented), same constraint the RAG collections already live under. |
| **Reflection corrupts the reply / orphans a tool cycle.** | The node returns only `reflect_turn_count`, never `messages`, and sits on the terminal edge after the reply is finalized — structurally unable to affect the conversation. |
| **Cross-agent / cross-user leakage.** | Namespace is unchanged `("memory", user_id, agent_id)`; `MemoryStore` is constructed per-(user,agent) from the runnable config, preserving today's isolation. |

## Acceptance criteria

1. **Duplicate facts collapse.** Saving "User is vegetarian" three times across turns
   yields **one** active record with `hits == 3`, not three bullets — verified by
   inspecting the store and the injected block.
2. **Contradictory new fact supersedes old.** After "User lives in Berlin" then "User
   moved to Lisbon", a reflection pass marks the Berlin record `superseded_by` the
   Lisbon record; `load_memories` returns only Lisbon.
3. **Injected block stays bounded and high-signal.** Across a long session the
   `Long-term memories` block never exceeds `top_n` records and is ordered by
   salience×recency — load-bearing facts on top, trivia evicted.
4. **No fact is hard-deleted on the first pass.** Superseded records remain in the
   store with their tombstone (audit trail); `hard_prune` defaults off.
5. **`enabled: false` restores today's behavior exactly** — blind append, return-all,
   no reflection node, no semantic dedup.
6. **Dev↔prod parity.** The same dedup + reflection behavior holds on `SqliteStore`
   (dev) and `PostgresStore` (prod) with no code change — only `DATABASE_URL` differs.

## Testing

- **Config** — `MemoryConfig` validators reject `dedup_threshold` out of `[0,1]`,
  `salience_weight` out of `[0,1]`, `top_n < 1`, `reflect_every_k < 1`; missing
  `memory_policy.yaml` → library defaults.
- **`MemoryRecord` round-trip** — `to_value()` / `from_item()` is lossless and
  JSON-serializable (Sqlite/Postgres parity); timestamps and tombstones survive.
- **Dedup-on-write** (semantic) — with a stub store whose `search` returns a
  controllable `.score`, `upsert` of a near-duplicate (`score >= dedup_threshold`)
  bumps `hits`/`salience`/`updated_at` and writes **no** new key; a dissimilar
  content appends a new record. Tombstoned records are never matched as duplicates.
- **Dedup fallback** (no index) — `_semantic == False` path uses substring containment;
  exact and substring matches merge, unrelated text appends.
- **Ranked read** — `load(top_n)` excludes tombstones, sorts by `salience×recency`,
  and caps at `top_n`; a high-salience-but-old record vs. a low-salience-but-fresh one
  rank per the configured `salience_weight`.
- **Reflection** — with a stub reflector: merge collapses two records to one; a
  contradiction sets `superseded_by`; malformed JSON → originals returned unchanged
  (no loss). `make_reflector` uses a tool-free LLM (assert no `bind_tools`).
- **Node gating** — `enabled: false` → `{}`; under-cadence turn → `{reflect_turn_count: n+1}`
  only (no LLM call); due turn (every K, or over threshold) → reflector invoked and
  store written; reflector raises → turn still succeeds, counter still advances.
- **Graph integration** — `reflect_memory` sits on the terminal reply edge; a blocked
  input and an empty-reply fallback do **not** route through it; `reflect_turn_count`
  restored on `--thread` resume from the checkpoint.
- **End-to-end (dev)** — scripted session: save a fact, contradict it, run past
  `reflect_every_k`; assert the injected block shows the current fact only, bounded to
  `top_n`, and the superseded record persists with a tombstone.
- **Verification gate** — `mypy .` clean + the suite; manual long-session smoke test
  confirming the memory block stays bounded and high-signal.

## Phased task checklist

**Phase 1 — Structured records + dedup-on-write (no LLM).**
- [ ] `app/memory/models.py`: `MemoryRecord` dataclass + `MemoryConfig` pydantic + validators.
- [ ] `app/memory/store.py`: add `index=_INDEX` to both backends (+ index fallback);
      `MemoryStore` with `upsert`/`load`/`all_records`/`_rank`; back-compat `save_memory`/`load_memories` shims.
- [ ] `app/core/config.py`: `load_memory_config()`. `app/core/agent_profiles.py`: `load_memory_config()`.
- [ ] `app/agents/default/memory_policy.yaml` (+ `researcher`).
- [ ] `app/graph/nodes.py`: ranked `top_n` injection at `:104`; dedup-threading `save_memory` tool at `:307`.
- [ ] Tests: record round-trip, dedup (semantic + fallback), ranked read, config validators.
- [ ] Proves: dedup collapses duplicates, block is bounded, dev↔prod parity — **zero LLM risk**.

**Phase 2 — Post-turn reflection node.**
- [ ] `app/core/config.py`: `get_reflection_llm()` (mirror `get_summary_llm`).
- [ ] `app/memory/reflection.py`: `make_reflector` (consolidate/supersede/rank; JSON-safe).
- [ ] `app/memory/node.py`: `make_reflect_memory_node` (gated, post-turn, store-only writes).
- [ ] `app/graph/state.py`: `+ reflect_turn_count` (batched with the shared state coordination).
- [ ] `app/graph/graph.py`: `_build_reflect_node` + redirect real-reply terminal edges → `reflect_memory`.
- [ ] Tests: reflection merge/supersede, node gating, graph integration, `--thread` counter restore.
- [ ] Benchmark: does a contradicted fact get superseded and disappear from the injected block?

**Phase 3 — Tuning & observability.**
- [ ] Langfuse span per reflection (records in/out, superseded count, latency); counters for dedup-merge rate.
- [ ] Tune `dedup_threshold`, `salience_weight`, `recency_half_life_days`, `reflect_every_k` against real transcripts.
- [ ] Optional cheaper/faster `reflect_model` to shrink the periodic latency.

**Phase 4 — Optional enhancements.**
- [ ] `hard_prune`: conservatively `store.delete` long-tombstoned records (default off; audit window first).
- [ ] Wire compaction `extract_facts` → `MemoryStore.upsert(source="compaction")` (one dedup path).
- [ ] Migrate the standalone node to a Hooks `post_turn` handler once [01 Hooks](01-hooks-framework.md) lands; drop the graph edge.
