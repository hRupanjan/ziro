# Fast Startup & Background Model Warmup Plan

> Plan **24** · Track **I** (Performance & Startup) · **Independent — no hard deps**
> (every touched file is shipped) · Size: **L**
> Soft (relied on, never blocking): [`12-cli-revamp.md`](12-cli-revamp.md) (the
> `TurnRunner` session + TUI footer this plan extends) and
> [`15-thinking-switch.md`](15-thinking-switch.md) (the footer-indicator precedent).
> Both are **shipped**.
> Roadmap card: [`../../ROADMAP.md`](../../ROADMAP.md) **F24** (Track I).

## Context

Cold start to an interactive prompt is **~20 seconds**, and the whole of it blocks
*before* the banner/TUI paints — the screen is empty the entire time, which is why
it "feels like loading." The cost was measured on the current branch (Windows,
`.venv`, Python 3.12, warm disk cache, ordinary network) by instrumenting the real
critical path (`import app.cli.runner` → `get_store()` → `get_agent_llm()` →
`build_graph()`):

| Cumulative | Phase | What blocks |
|---|---|---|
| **5.1 s** | imports | `import app.cli.runner` pulls in **torch (1.5 s) + transformers (1.25 s)** + langchain/langgraph |
| **16.0 s** | weights | `get_store()` → `get_embeddings()`: `import sentence_transformers` (~7 s) + **HF Hub network metadata checks (~9 s)** + weight file load (<1 s) |
| **17.8 s** | network | `get_agent_llm` → synchronous OpenRouter `/models` fetch (~1.8 s here; **10 s timeout** on a slow link) |
| **20.5 s** | index | `build_graph` → `index_descriptions()` re-embeds every tool description (~2.7 s) |

Three independent facts drive this, each proven:

**1. The embedding model load is ~20 s, and ~9 s of it is *network*, not disk.**
`get_embeddings()` ([`app/core/config.py:460-471`](../../app/core/config.py))
builds `sentence-transformers/all-MiniLM-L6-v2` via `HuggingFaceEmbeddings`. The
"Loading weights" progress bar a user sees finishes in <1 s — the model is **already
cached locally**. The real cost is `import sentence_transformers` (~7 s) plus
HuggingFace Hub revision/etag checks against `huggingface.co`. Proof: setting
`HF_HUB_OFFLINE=1` drops the constructor from **9242 ms → 321 ms (28×)** with the
identical cached model.

**2. The weight load sits on the pre-UI critical path, twice, synchronously.**
`get_store()` ([`app/memory/store.py:26-35`](../../app/memory/store.py)) calls
`get_embeddings()` eagerly inside `_build_index()` just to attach a vector index to
the memory store — forcing the full ~16 s load before anything renders.
`build_graph()` then calls `registry.index_descriptions()`
([`app/graph/graph.py:241`](../../app/graph/graph.py)) which embeds every tool
description. In the TUI, `_launch_tui` blocks on `started.wait()`
([`app/main.py:447`](../../app/main.py)) until that whole build finishes, so the
Textual app does not paint for ~20 s.

**3. The OpenRouter catalog fetch is a blocking network call on the path.**
`model_specs._fetch_catalog()`
([`app/core/model_specs.py:86-104`](../../app/core/model_specs.py)) does a
synchronous `httpx.get(.../models, timeout=10.0)`, triggered at build time via
`get_agent_llm` → `resolve_output_budget`. On a slow link this alone can add up to
10 s.

### Why a naive fix is wrong here

The obvious shortcut — *show the UI immediately and let the first searches fall back
to keyword/substring while the model warms* — is **not acceptable**. The registry
already degrades to keyword search when the vector index is unavailable
([`app/tools/registry.py:180-195`](../../app/tools/registry.py)) and the memory
store degrades to substring dedup
([`app/memory/store.py:101-119`](../../app/memory/store.py)). Those are legitimate
*permanent-offline* fallbacks, but using them **during warmup** would mean the first
turn returns lower-precision results than the same query returns thirty seconds
later — i.e. **the user is shown a worse answer because of a timing accident.** The
governing requirement for this feature is: **never serve degraded or incorrect data
at any point.** Speed must come from *when* work happens, never from *quietly doing
less of it*.

### The enabling principle: "defer, don't degrade"

The two things that are currently fused — **UI readiness** (banner, prompt,
transcript shell) and **data readiness** (the embedding model + vector indices) —
are separable. We can paint the UI in ~5 s while the model loads on a background
thread, **provided every consumer that needs embeddings *awaits readiness* (showing
honest progress) instead of falling back to a degraded path.** Concretely:

- **Warming** (the model is loading, started at launch) ⇒ a consumer **blocks until
  ready**, then returns the correct semantic result.
- **Permanently unavailable** (genuinely offline + uncached, or `sqlite-vec`
  missing) ⇒ the *existing, documented* keyword/substring fallback — unchanged from
  today, and the only thing possible.

The warmup window is the only new state, and it never produces a degraded answer —
it produces a short, visible wait. Because the warm starts at launch and overlaps
MCP connect + graph build, by the time a user finishes typing their first message it
is almost always already `ready`, so the wait is usually zero.

## Goals / Non-Goals

**Goals**

1. **Decouple UI readiness from model readiness.** The banner/TUI paints in ~5 s
   (imports + a non-blocking graph build); the embedding model loads on a daemon
   thread started at launch.
2. **A process-wide `EmbeddingsProvider` readiness gate.** It owns the single model
   instance and exposes three states (`cold` / `warming` / `ready` / `failed`).
   `get_embeddings()` becomes a thin delegation that **blocks-until-ready** (and
   loads inline if nobody warmed it) — so **every existing caller still receives a
   fully-loaded model, exactly as today.** The only new capability is *pre-warming*
   in the background.
3. **"Defer, don't degrade" everywhere embeddings are consumed.** `registry.search`,
   the memory store, and the retriever wait for `ready` during warmup and use the
   correct semantic path; the keyword/substring fallback fires **only** when
   embeddings are permanently unavailable. No query ever returns a warmup-degraded
   result.
4. **Kill the ~9 s HF Hub network stall, correctness-safely.** The stall is
   huggingface_hub resolving the model repo's revision/etags against `huggingface.co`
   on every construct. **Verified during implementation:** the `local_files_only`
   *kwarg* does **not** suppress it (still ~9.8 s), and setting `HF_HUB_OFFLINE` at
   *runtime* is too late — `huggingface_hub.constants.HF_HUB_OFFLINE` is read **once
   at import**. The only thing that works is setting the env var **before
   huggingface_hub is imported** (proven: 9242 ms → 321 ms). So a tiny
   `app/_hf_bootstrap.py` runs from `app/__init__.py` (the guaranteed-first
   chokepoint, before any transformers/hub import) and sets `HF_HUB_OFFLINE=1`
   **only when the embeddings model is already cached** (a pure filesystem check) or
   when `DEEPAGENT_EMBEDDINGS_OFFLINE=1` forces it. Cached ⇒ offline (fast, no drift
   against the FAISS index, no network); not cached ⇒ stay online so the one-time
   download still works; an explicit user `HF_HUB_OFFLINE` is never overridden. The
   decision is made *before* the load, so no in-process online fallback is needed.
5. **Take the model catalog off the critical path.** Disk-cache the OpenRouter
   `/models` catalog (`data/model_catalog.json`) with a TTL and refresh it in the
   background; the existing conservative catalog-miss fallback covers any turn that
   races the first fetch.
6. **An honest readiness indicator.** The TUI footer / REPL banner shows
   `● warming…` until the provider is `ready`; the first turn that needs embeddings
   *awaits* readiness rather than running with missing memories or degraded search.
7. **A pre-download step so the offline pin is always safe.** `app/cli/startup.py`
   gains `ensure_embeddings()` so a provisioned machine never hits the online
   fallback.
8. **Zero behavioural change when warm is not used** (tests, the indexer CLI,
   `chat_once`): `get_embeddings()` keeps returning a loaded model on demand.

**Non-Goals**

- **No graph-topology change, no `AgentState` field, no checkpoint change.** This is
  a startup-orchestration + config-layer feature.
- **No accuracy/precision change.** The embedding model, FAISS/PGVector indices,
  dedup thresholds, and search ranking are untouched. We change *when* the model
  loads and *who waits for it*, never *what it computes*.
- **No new runtime dependency.** Pure stdlib `threading` + the existing
  `httpx`/`langchain-huggingface` plumbing.
- **No removal of the offline fallbacks.** Keyword search and substring dedup remain
  for the genuinely-offline case; we only stop using them *during warmup*.
- **No attempt to delete the torch/transformers import** (Lever 4 below is an
  explicit, separately-gated stretch). torch is needed for embeddings regardless;
  this plan overlaps its cost with the warm rather than eliminating it.

## Key abstractions

### 0. The HF offline bootstrap (`app/_hf_bootstrap.py` + `app/__init__.py`, NEW)

`HF_HUB_OFFLINE` must be set **before** `huggingface_hub` is imported (its constant
is frozen at import), and `huggingface_hub` is pulled in very early (via
`langchain_core.language_models.base` → `transformers`). The only chokepoint that
runs before that is `app/__init__.py`, so a tiny, import-light helper lives there:

```python
# app/_hf_bootstrap.py (NEW) — imports ONLY os; called from app/__init__.py
import os

_EMB_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def _hub_cache_dir() -> str:
    cache = os.environ.get("HUGGINGFACE_HUB_CACHE")
    if cache:
        return cache
    home = os.environ.get("HF_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache", "huggingface"
    )
    return os.path.join(home, "hub")


def _embeddings_cached(model: str = _EMB_MODEL) -> bool:
    folder = "models--" + model.replace("/", "--")
    snapshots = os.path.join(_hub_cache_dir(), folder, "snapshots")
    if not os.path.isdir(snapshots):
        return False
    for snap in os.listdir(snapshots):  # a usable snapshot has the model config
        if os.path.exists(os.path.join(snapshots, snap, "config.json")):
            return True
    return False


def configure_hf_offline() -> bool:
    """Set HF offline env BEFORE huggingface_hub imports, when the embeddings model
    is cached (or forced). Returns True iff offline was enabled. MUST run first."""
    explicit = os.environ.get("HF_HUB_OFFLINE")
    if explicit is not None:  # never override an operator's explicit choice
        return explicit not in ("0", "", "false", "False")
    forced = os.environ.get("DEEPAGENT_EMBEDDINGS_OFFLINE", "") in ("1", "true", "True")
    if forced or _embeddings_cached():
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        return True
    return False
```

```python
# app/__init__.py (NEW content) — runs before any app submodule import
from app._hf_bootstrap import configure_hf_offline

configure_hf_offline()
```

> This is the corrected Lever 1: a *scoped, cache-aware* env set, not the global
> always-offline flag and not the (proven-ineffective) `local_files_only` kwarg. It
> only goes offline when the model is already cached, so a fresh machine still
> downloads once; `app/cli/startup.py:ensure_embeddings` (Phase 5) guarantees the
> cache exists on a provisioned host.

### 1. `EmbeddingsProvider` — the readiness gate (`app/core/embeddings.py`, NEW)

The single owner of the embedding model lifecycle. Replaces the bare `@lru_cache`
on `get_embeddings()` with an explicit state machine + a `threading.Event`. It is
deliberately tiny and dependency-free.

```python
# app/core/embeddings.py (NEW)
"""Process-wide embedding-model lifecycle with an explicit readiness gate.

The model load is ~20s cold (mostly sentence-transformers import + HF Hub metadata
checks). This provider lets that load run on a daemon thread started at launch while
the UI paints, and guarantees every consumer receives the SAME fully-loaded model —
callers that arrive during warmup BLOCK until ready (defer), they never receive a
degraded substitute (don't degrade)."""

from __future__ import annotations

import threading
from enum import Enum
from typing import Optional

from loguru import logger


class EmbState(str, Enum):
    COLD = "cold"        # nothing started
    WARMING = "warming"  # background load in flight
    READY = "ready"      # model loaded, usable
    FAILED = "failed"    # load failed (e.g. offline + uncached) — permanent fallback


class EmbeddingsProvider:
    def __init__(self) -> None:
        self._state = EmbState.COLD
        self._model = None
        self._ready = threading.Event()
        self._lock = threading.Lock()

    @property
    def state(self) -> EmbState:
        return self._state

    def is_ready(self) -> bool:
        return self._state is EmbState.READY

    def _load(self):
        """Construct the model. The ~9s HF Hub stall is already avoided by the early
        app._hf_bootstrap.configure_hf_offline() (which set HF_HUB_OFFLINE before
        huggingface_hub imported, when the model is cached). Here we just build."""
        from langchain_huggingface import HuggingFaceEmbeddings

        return HuggingFaceEmbeddings(
            model_name="sentence-transformers/all-MiniLM-L6-v2"
        )

    def start_warming(self) -> None:
        """Kick the load on a daemon thread (idempotent). Returns immediately."""
        with self._lock:
            if self._state is not EmbState.COLD:
                return
            self._state = EmbState.WARMING
        threading.Thread(
            target=self._warm_run, name="embeddings-warmup", daemon=True
        ).start()

    def _warm_run(self) -> None:
        try:
            model = self._load()
            with self._lock:
                self._model = model
                self._state = EmbState.READY
        except Exception as exc:  # noqa: BLE001 — degrade permanently, never crash
            logger.warning("embeddings warm failed; offline fallbacks active: {}", exc)
            with self._lock:
                self._state = EmbState.FAILED
        finally:
            self._ready.set()

    def get(self, timeout: Optional[float] = None):
        """Return the loaded model, BLOCKING until ready. If nobody warmed it, load
        inline (back-compat: tests / the indexer CLI / chat_once). Returns None only
        on permanent failure, so callers can take the documented offline fallback."""
        if self._state is EmbState.READY:
            return self._model
        if self._state is EmbState.COLD:  # no background warm → synchronous load
            self.start_warming()
        self._ready.wait(timeout)
        return self._model  # None iff FAILED

    def wait_ready(self, timeout: Optional[float] = None) -> bool:
        """Block until the warm settles; True iff the model is usable."""
        self._ready.wait(timeout)
        return self._state is EmbState.READY


_PROVIDER = EmbeddingsProvider()


def get_provider() -> EmbeddingsProvider:
    return _PROVIDER
```

`get_embeddings()` ([`app/core/config.py:460-471`](../../app/core/config.py)) loses
its `@lru_cache` and delegates — preserving its exact contract (always returns a
loaded model, blocking as needed):

```python
# app/core/config.py — get_embeddings (CHANGED: delegate to the provider)
def get_embeddings():
    """The shared sentence-transformers embedding model (process-wide singleton).

    Delegates to EmbeddingsProvider: returns the loaded model, blocking until the
    background warm (started at launch) completes, or loading inline if nothing
    warmed it. The blocking-until-ready contract means callers NEVER receive a
    degraded substitute — a warmup-time caller waits, it is not handed a stub."""
    from app.core.embeddings import get_provider

    return get_provider().get()
```

> The `dims=384` constant the memory store needs is static, so the store can build
> its index config **without** the model present (see (2)). Only actual embed calls
> touch the model — and those go through `get_embeddings()` → `provider.get()`,
> which blocks-until-ready.

### 2. Lazy-embed store proxy — `get_store()` stops blocking (`app/memory/store.py`)

`_build_index()` currently calls `get_embeddings()` eagerly, which is the *first*
~16 s block. Replace the eager call with a tiny `Embeddings` proxy that resolves the
real model (via the provider, blocking-until-ready) only on the **first actual embed
call** — which happens during a turn, not at store-open:

```python
# app/memory/store.py — _LazyEmbeddings + _build_index (CHANGED)
from langchain_core.embeddings import Embeddings


class _LazyEmbeddings(Embeddings):
    """Defers model resolution until the first embed call so opening the store does
    not block on the ~16s load. Resolution goes through the provider's
    blocking-until-ready get(), so the first memory put/search gets the REAL model
    (waiting if warm is still in flight) — never a degraded vector."""

    def _model(self) -> Embeddings:
        from app.core.config import get_embeddings

        m = get_embeddings()
        if m is None:  # permanent failure → signal "no semantic index"
            raise RuntimeError("embeddings unavailable")
        return m

    def embed_documents(self, texts):
        return self._model().embed_documents(texts)

    def embed_query(self, text):
        return self._model().embed_query(text)


def _build_index() -> dict | None:
    """Index config for native semantic search. Uses a lazy embedder so store-open
    never blocks; dims is static so no model is needed here."""
    try:
        from app.core.embeddings import get_provider

        if get_provider().state.value == "failed":
            return None  # permanent failure → substring dedup (documented offline mode)
        return {"dims": 384, "embed": _LazyEmbeddings(), "fields": ["content"]}
    except Exception as exc:  # noqa: BLE001
        logger.warning("memory index unavailable; substring dedup: {}", exc)
        return None
```

> `SqliteStore`/`PostgresStore` validate `dims` at `setup()` but only call `embed`
> on a real `put`/`search`, so the proxy keeps store-open instant while preserving
> semantic dedup the moment the model is ready. The substring-dedup fallback
> ([`store.py:112-119`](../../app/memory/store.py)) is now reached **only** on
> permanent failure — never during warmup.

### 3. "Defer, don't degrade" in the retriever + registry

Two edits enforce the invariant on the read path.

**(a) Remove the synchronous index from `build_graph`'s critical path**
([`app/graph/graph.py:238-243`](../../app/graph/graph.py)). Indexing tool
descriptions needs the model; doing it inline blocks the build. Instead, hand the
registry to the provider's warm so the tools index is built **as the last step of
the warm** (model ready → index tools → mark ready):

```python
# app/graph/graph.py — REPLACE the inline index_descriptions() call (lines 238-243)
# Old:
#     try:
#         registry.index_descriptions()
#     except Exception as e:
#         print(f"Warning: tool description indexing failed ...: {e}")
# New — schedule the index on the warm thread (built when the model is ready):
from app.core.embeddings import get_provider

get_provider().schedule_index(lambda: registry.index_descriptions())
get_provider().start_warming()   # idempotent; ensures the warm is running
```

`schedule_index` is a two-line addition to the provider: store the callable and, if
already `ready`, run it now; otherwise the `_warm_run` `finally`-block runs it right
after the model loads (guarded, non-fatal). MCP's post-connect re-index
([`app/tools/mcp_manager.py:367`](../../app/tools/mcp_manager.py)) is unchanged — by
the time MCP connects, the model is warm, so that call is now fast.

**(b) `registry.search` waits during warmup, degrades only on permanent failure**
([`app/tools/registry.py:155-195`](../../app/tools/registry.py)). The existing
keyword fallback stays, but is gated behind a readiness wait so it is reached only
when embeddings are genuinely unavailable:

```python
# app/tools/registry.py — search (CHANGED: wait-during-warm, then existing logic)
def search(self, query: str, k: int = 5, allow=None) -> list[ToolDescriptor]:
    allow = allow if allow is not None else self._allow

    from app.core.embeddings import EmbState, get_provider
    from app.rag.retriever import _load_vectorstore

    provider = get_provider()
    if provider.state is EmbState.WARMING:
        provider.wait_ready()          # DEFER — block until the real index is ready
    vs = (
        None
        if provider.state is EmbState.FAILED   # permanent → keyword fallback below
        else _load_vectorstore(_TOOLS_COLLECTION)
    )
    if vs is not None:
        results = vs.similarity_search(query, k=k * 3)
        descriptors = [ ... ]          # UNCHANGED semantic path
        if descriptors:
            return descriptors[:k]
    # Keyword fallback — UNCHANGED; now reached only when embeddings are unavailable.
    ...
```

> `_load_vectorstore` ([`app/rag/retriever.py:17-46`](../../app/rag/retriever.py))
> already calls `get_embeddings()` (now blocking-until-ready) and caches the
> vectorstore, so `search_rag`/`search_skills` inherit the same defer-don't-degrade
> behaviour with no further change. The existing
> `warm_retrieval_in_background` helper ([`retriever.py:49-78`](../../app/rag/retriever.py))
> is folded into the provider warm and its REPL-only call site
> ([`app/commands/session.py:139-141`](../../app/commands/session.py)) is removed
> (superseded — the provider warms in both faces now).

### 4. Disk-cached model catalog (`app/core/model_specs.py`)

`_catalog()` ([`model_specs.py:107-111`](../../app/core/model_specs.py)) gains a
disk layer in front of the network fetch: read `data/model_catalog.json` if present
and younger than the TTL; otherwise fetch, parse, and write it. The fetch can also
be kicked from the warm thread so even a cold disk cache never blocks startup — any
turn that races it falls back to the existing conservative `None` path.

```python
# app/core/model_specs.py — disk cache layer (NEW helpers + _catalog change)
import json, os, time
from app.core.paths import DATA_DIR

_CATALOG_PATH = DATA_DIR / "model_catalog.json"
_CATALOG_TTL_S = 24 * 3600  # specs change rarely; daily refresh is ample


def _read_disk_catalog() -> dict[str, ModelSpec] | None:
    try:
        st = os.stat(_CATALOG_PATH)
        if (time.time() - st.st_mtime) > _CATALOG_TTL_S:
            return None
        raw = json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))
        return {mid: _spec_from_dict(d) for mid, d in raw.items()}
    except Exception:  # noqa: BLE001 — missing/corrupt cache → refetch
        return None


def _write_disk_catalog(catalog: dict[str, ModelSpec]) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        payload = {mid: _spec_to_dict(s) for mid, s in catalog.items()}
        _CATALOG_PATH.write_text(json.dumps(payload), encoding="utf-8")
    except Exception:  # noqa: BLE001 — cache write is best-effort
        pass


def _catalog() -> dict[str, ModelSpec]:
    global _CATALOG
    if _CATALOG is None:
        disk = _read_disk_catalog()
        if disk is not None:
            _CATALOG = disk
        else:
            _CATALOG = _fetch_catalog()
            if _CATALOG:
                _write_disk_catalog(_CATALOG)
    return _CATALOG
```

> `_spec_to_dict` / `_spec_from_dict` are two trivial (de)serialisers for the frozen
> `ModelSpec` (frozensets → lists and back). The `httpx.get` timeout
> ([`model_specs.py:94`](../../app/core/model_specs.py)) drops from `10.0` to `5.0`
> so even a first-ever cold fetch can't stall the path for long. The conservative
> catalog-miss behaviour (`supports_parameter → None ⇒ permissive`,
> `resolve_output_budget → default_context_window`) is unchanged — a stale or absent
> catalog never produces *wrong* user-facing output, only a conservative request
> size.

### 5. UI readiness indicator + paint-before-warm

`_launch_tui` ([`app/main.py:396-461`](../../app/main.py)) currently blocks on
`started.wait()` until the *entire* build (incl. the ~16 s embeddings load) finishes.
With (1)–(3), the build no longer loads embeddings, so `started.set()` fires in ~5 s
and the TUI paints while the warm runs. The footer shows the live state and the
first embedding-dependent turn awaits readiness:

```python
# app/cli/runner.py — _rebuild (CHANGED: start the warm early, don't await it)
async def _rebuild(self) -> None:
    assert self._store is not None
    from app.core.embeddings import get_provider
    get_provider().start_warming()          # kick the daemon load; returns instantly
    llm = self._build_llm()                  # catalog now disk-cached / backgrounded
    registry = build_local_registry(self._store, profile=self.profile)
    ...                                      # MCP connect overlaps the warm
    self._wire_graph(llm)                    # build_graph no longer loads embeddings
```

The footer indicator mirrors the F15 effort pattern
([`app/tui/widgets.py:333-335`](../../app/tui/widgets.py)): `StatusFooter.set_status`
gains a `warming: bool` that renders `● warming…` (amber) until
`get_provider().is_ready()`, polled on the TUI's existing render tick. The REPL
banner ([`app/main.py:39-58`](../../app/main.py)) appends `(warming…)` to the head
line when the provider is not yet ready at print time.

## Architecture

```
BEFORE (everything serial, UI last):
  import runner (5s) → get_store()+get_embeddings() (16s) → catalog (1.8s)
      → build_graph+index (20.5s) → started.set() → TUI paints ……… ~20s blank screen

AFTER (UI first, model warms in background):
  import runner (5s) ─┬─► start_warming()  ──►  [daemon] load model (offline pin, ~7s)
                      │                                     └─► index tool descriptions
                      │                                              └─► state = READY
                      ├─► get_store()  (lazy embed proxy — instant)
                      ├─► build_local_registry + MCP connect   (overlaps the warm)
                      └─► build_graph (no embed)  →  started.set()  →  TUI paints  ~5s
                                                                          │ footer: ● warming…
  first turn ─► needs embeddings? ─► provider.get() blocks-until-ready (usually 0; ≤ a few s)
                                       └─ returns the REAL model → correct semantic result
                                          (NEVER keyword/substring during warmup)

  Graph topology (UNCHANGED): START → [input_guard]? → [compaction]? → agent ↔ tools → [output_guard]? → END
```

The decisive properties:

- **UI readiness ≠ data readiness.** `started.set()` no longer waits on the model;
  the warm overlaps MCP connect (network) and graph build, which are themselves the
  next-largest costs.
- **Defer, don't degrade.** Every embedding consumer routes through
  `provider.get()` / `wait_ready()`, which *block until the real model is ready*.
  The keyword/substring fallbacks fire only on `FAILED` (permanent), so a warmup
  never changes an answer.
- **Correctness-positive offline pin.** `local_files_only=True` removes the ~9 s HF
  Hub round-trip *and* pins the embedding space to the cached revision the FAISS
  index was built against, eliminating silent drift; the online fallback covers the
  never-downloaded case.

## State changes

**None in `AgentState`** ([`app/graph/state.py`](../../app/graph/state.py)) — no
field, no reducer, no checkpoint-shape change. The only new runtime state is the
process-wide `EmbeddingsProvider` singleton (`cold/warming/ready/failed`), which
lives entirely outside the checkpointed `messages` channel. A `--thread` resume is
byte-identical to today.

## File-level changes

```
app/_hf_bootstrap.py       # NEW — cache-aware HF_HUB_OFFLINE setter (imports only os)
app/__init__.py            # CHANGED — calls configure_hf_offline() first (before any hub import)
app/core/embeddings.py     # NEW — EmbeddingsProvider readiness gate + _PROVIDER singleton
app/core/config.py         # CHANGED — get_embeddings() delegates to the provider (drop @lru_cache)
app/memory/store.py        # CHANGED — _LazyEmbeddings proxy; _build_index() no longer eager-loads
app/graph/graph.py         # CHANGED — replace inline index_descriptions() with schedule_index + start_warming
app/tools/registry.py      # CHANGED — search() waits during warm; keyword fallback only on FAILED
app/rag/retriever.py       # CHANGED — fold warm_retrieval into the provider; drop the standalone bg helper
app/commands/session.py    # CHANGED (small) — remove the REPL-only warm_retrieval_in_background call
app/core/model_specs.py    # CHANGED — disk cache (data/model_catalog.json) + TTL; timeout 10→5; (de)serialisers
app/cli/runner.py          # CHANGED (small) — _rebuild() calls start_warming() early, does not await it
app/main.py                # CHANGED (small) — REPL banner shows "warming…"; ensure warm kicked in chat()
app/tui/widgets.py         # CHANGED (small) — StatusFooter shows the warming indicator
app/tui/app.py             # CHANGED (small) — poll get_provider().is_ready() on the render tick
app/cli/startup.py         # CHANGED — ensure_embeddings() pre-downloads all-MiniLM-L6-v2
tests/test_startup_perf.py # NEW
```

## Config examples

A single optional env override (default behaviour needs no config):

```bash
# .env — optional. Force a fully-offline embeddings build (CI / air-gapped). When
# set, the provider skips even the one-time online fallback and goes straight to
# FAILED if the model is not cached (substring/keyword fallbacks then apply).
DEEPAGENT_EMBEDDINGS_OFFLINE=1
```

Pre-download so the offline pin is always satisfied (extends the existing command):

```bash
python -m app.cli.startup        # now also downloads all-MiniLM-L6-v2 (ensure_embeddings)
```

## Integration points

| Where | File:line (current) | Change |
|---|---|---|
| Embedding model construct | [`app/core/config.py:460-471`](../../app/core/config.py) | `get_embeddings()` delegates to `EmbeddingsProvider.get()` (blocking-until-ready); `@lru_cache` removed (provider holds the singleton). |
| Memory index build | [`app/memory/store.py:26-35`](../../app/memory/store.py) | `_build_index()` uses `_LazyEmbeddings` — store-open no longer blocks; static `dims=384`. |
| Tool-description index | [`app/graph/graph.py:238-243`](../../app/graph/graph.py) | Inline `index_descriptions()` replaced by `provider.schedule_index(...)` + `start_warming()` — off the build path. |
| Tool semantic search | [`app/tools/registry.py:155-195`](../../app/tools/registry.py) | `search()` waits while `WARMING`; keyword fallback reached only on `FAILED`. |
| RAG/skills vectorstore | [`app/rag/retriever.py:17-46`](../../app/rag/retriever.py) | Unchanged logic; inherits blocking-until-ready via `get_embeddings()`. The standalone `warm_retrieval_in_background` is folded into the provider. |
| REPL warm call site | [`app/commands/session.py:139-141`](../../app/commands/session.py) | Removed — the provider warms in both faces. |
| Model catalog fetch | [`app/core/model_specs.py:86-111`](../../app/core/model_specs.py) | Disk cache + TTL in `_catalog()`; `httpx` timeout 10→5; conservative miss path unchanged. |
| TUI build gate | [`app/main.py:447`](../../app/main.py), [`app/cli/runner.py:155-176`](../../app/cli/runner.py) | `_rebuild()` starts the warm early and does **not** await it; `started.set()` fires once the (embed-free) graph is built. |
| Readiness indicator | [`app/tui/widgets.py:333-335`](../../app/tui/widgets.py), [`app/tui/app.py`](../../app/tui/app.py), [`app/main.py:39-58`](../../app/main.py) | Footer/banner show `● warming…` until `provider.is_ready()`. |
| Pre-download | [`app/cli/startup.py:61-65`](../../app/cli/startup.py) | `ensure_embeddings()` added to `__main__`. |
| Graph topology | [`app/graph/graph.py`](../../app/graph/graph.py) | **No edge change.** |
| `AgentState` | [`app/graph/state.py`](../../app/graph/state.py) | **No change.** |

## Risks

| Risk | Mitigation |
|------|-----------|
| **Warmup-time query returns a degraded result** (the cardinal sin). | "Defer, don't degrade": every consumer routes through `provider.get()`/`wait_ready()`, which **block until `READY`**. Keyword/substring fallbacks are gated behind `state is FAILED`, so they are unreachable during warmup. A test asserts that with the provider `WARMING`, `registry.search` blocks and returns the **semantic** result, never the keyword list. |
| **Offline pin breaks a never-downloaded machine.** | The bootstrap only sets `HF_HUB_OFFLINE` when the model is **already cached** (filesystem check) — a fresh machine stays online and downloads once, then is offline-fast forever after; `app/cli/startup.py:ensure_embeddings` pre-caches it. Only `DEEPAGENT_EMBEDDINGS_OFFLINE=1` (opt-in) forces offline regardless, and then a missing model yields the **documented** substring/keyword mode — still never *wrong*, just lower precision, exactly as a genuinely offline run today. |
| **`local_files_only` kwarg / runtime `HF_HUB_OFFLINE` don't work** (discovered in implementation). | The kwarg leaves the ~9.8 s repo-metadata resolution in place, and the offline constant is frozen at huggingface_hub import. The env var is therefore set in `app/__init__.py` **before** any hub import — the one placement that actually takes effect (verified: 321 ms construct). |
| **Blocking a coroutine on a `threading.Event`** (the graph loop pausing during a warm-racing turn). | In the TUI the graph runs on a dedicated background loop thread, so the block pauses only that turn, never the UI thread. The wait is bounded (the warm started at launch and overlaps MCP/build) and visible (`● warming…`). An optional refinement threads `await asyncio.to_thread(provider.get)` for the async tool path; noted, not required for correctness. |
| **Stale disk-cached catalog → wrong token budget.** | 24 h TTL + best-effort background refresh; the conservative catalog-miss fallback (`default_context_window`, permissive `supports_parameter`) means a stale/absent catalog yields a *conservative request size*, never wrong displayed data. A corrupt cache file is caught and refetched. |
| **First turn fires before the warm completes and feels slow.** | This replaces a *guaranteed* 20 s blank screen with a UI in ~5 s plus an *occasional, visible* short wait only if the user types within a few seconds — and only on the first embedding-dependent turn. Net perceived latency is strictly better; the indicator makes the wait honest. |
| **Two threads racing the first `get_embeddings()`** (double-construct). | `EmbeddingsProvider` guards state transitions with a `threading.Lock`; `start_warming()` is idempotent (no-op unless `COLD`); `get()` on `COLD` starts the warm then waits on the shared `Event` — only one load ever runs. |
| **`mypy` / type-safety branch friction from the lazy proxy.** | `_LazyEmbeddings` subclasses `langchain_core.embeddings.Embeddings` and implements both abstract methods with concrete signatures; the provider is fully typed. No `Any`-typed shims. Runs clean under the branch's `mypy .` gate. |
| **Regression for non-warm callers** (indexer CLI, tests, `chat_once`). | `get_embeddings()` keeps its exact contract: `provider.get()` on `COLD` loads inline and returns the model, so any path that never calls `start_warming()` behaves as today (just without the removed `@lru_cache`, which the singleton replaces). |

## Acceptance criteria

1. **UI paints in ≈5 s, not ≈20 s.** A timed launch shows `started.set()` (TUI) /
   the banner (REPL) within ~5 s on a warm disk cache; the embedding model finishes
   loading on the background thread afterward. (Measured before/after in the manual
   smoke; the import + build path carries no `get_embeddings()` call.)
2. **No degraded result during warmup — ever.** With the provider forced to
   `WARMING`, `registry.search`, memory dedup, and `search_rag` **wait** and return
   the same semantic results they return when `READY`; the keyword/substring paths
   are exercised **only** when the provider is `FAILED`.
3. **HF Hub stall gone.** The embeddings construct issues no `huggingface.co`
   network call on a cached machine (`local_files_only=True`); construct time is
   sub-second beyond the import.
4. **Catalog off the path.** With `data/model_catalog.json` present and fresh,
   `get_agent_llm` triggers **zero** network fetch; a cold cache fetches once
   (≤5 s) and writes the file; a stale/corrupt cache refetches.
5. **Honest indicator.** The TUI footer / REPL banner shows `● warming…` until the
   provider is `ready`, then clears.
6. **Offline-safe.** With the model cached, a fully-offline launch
   (`DEEPAGENT_EMBEDDINGS_OFFLINE=1`, no network) reaches `READY` with no online
   call; with the model **absent** and offline, the provider goes `FAILED` and the
   documented substring/keyword fallbacks apply (no crash, no wrong data).
7. **Pre-download works.** `python -m app.cli.startup` downloads
   all-MiniLM-L6-v2 into the HF cache; a subsequent offline launch is `READY`.
8. **Back-compat.** `get_embeddings()` with no warm started returns a loaded model
   (inline); `mypy .` clean; existing memory/tools/rag/compaction suites pass
   unchanged (no accuracy change).

## Testing

`tests/test_startup_perf.py` — all offline (no real model load, no network); the
model and `HuggingFaceEmbeddings` are stubbed, and the provider's state is driven
directly:

- **Provider state machine** — a fresh provider is `COLD`; `start_warming()` →
  `WARMING` → (stub load) → `READY`; a load that raises → `FAILED`; `get()` on
  `READY` returns the model without blocking; `get()` on `COLD` triggers a warm then
  returns; `start_warming()` twice spawns one load (idempotent).
- **Defer-don't-degrade (the core invariant)** — with the provider `WARMING` (event
  unset), a `registry.search` call **blocks**, and once the stub flips to `READY`
  with a stub vectorstore, returns the **semantic** descriptors; assert the keyword
  branch is **not** taken. With the provider `FAILED`, the same call takes the
  keyword fallback. Mirror it for `MemoryStore._find_near_duplicate` (semantic when
  ready, substring only when `FAILED`).
- **`get_embeddings` delegation** — returns `provider.get()`; on `COLD` it loads
  inline (stub) and returns; `None` from a `FAILED` provider is propagated so the
  store/registry can branch.
- **Lazy store proxy** — `_build_index()` returns a dict whose `embed` is a
  `_LazyEmbeddings` and does **not** call `get_embeddings()` at build time (assert
  via a recording stub); the first `embed_query` resolves through the provider; a
  `FAILED` provider makes `_build_index()` return `None`.
- **`build_graph` does not load embeddings** — building a graph with a stub registry
  calls `provider.schedule_index` + `start_warming` and makes **zero**
  `get_embeddings()` calls on the build path (recording stub).
- **Catalog disk cache** — a fresh `data/model_catalog.json` is read without calling
  `_fetch_catalog` (patched to raise if hit); a file older than the TTL is ignored
  and refetched; a successful fetch writes the file; a corrupt file refetches;
  round-trip `_spec_to_dict`/`_spec_from_dict` preserves every `ModelSpec` field.
- **Catalog conservative fallback** — with no cache and `_fetch_catalog` returning
  `{}`, `supports_parameter → None` (permissive) and `resolve_output_budget` returns
  the default — proving a missing catalog never yields wrong sizing.
- **Indicator render** — `StatusFooter.set_status(warming=True)` includes
  `warming`; `render_banner` appends `(warming…)` when the provider is not ready.
- **`ensure_embeddings`** — invokes the HF download path once and is a no-op when the
  model is already cached (patched `find_spec`/loader).
- **No-regression** — `mypy .` clean; the graph/memory/tools/rag/compaction suites
  pass unchanged. Manual smoke: time a cold TUI launch (assert banner ≤ ~6 s),
  watch the footer `● warming…` clear, run a first turn that uses memory + a tool
  search and confirm results are identical to a fully-warmed run; relaunch offline
  (cached) and confirm `READY` with no network.

## Phased task checklist

- [ ] **Phase 1 — The offline bootstrap + readiness gate (no UI; the correctness core).**
  - [ ] `app/_hf_bootstrap.py` — `_hub_cache_dir`/`_embeddings_cached`/
        `configure_hf_offline` (imports only `os`); `app/__init__.py` calls it first.
  - [ ] `app/core/embeddings.py` — `EmbState`, `EmbeddingsProvider`
        (`start_warming`/`_warm_run`/`get` with re-entrant guard/`wait_ready`/
        `schedule_index`/`is_ready`/`state`), `_PROVIDER` + `get_provider()`. `_load`
        is a plain construct (offline handled by the bootstrap).
  - [ ] `app/core/config.py` — `get_embeddings()` delegates to the provider; drop
        `@lru_cache`.
  - [ ] `tests/test_startup_perf.py` — bootstrap cache-detection + provider
        state-machine + delegation tests; `mypy .` clean.

- [ ] **Phase 2 — Defer-don't-degrade on every consumer (the shippable correctness slice).**
  - [ ] `app/memory/store.py` — `_LazyEmbeddings` + `_build_index()` non-eager;
        substring fallback gated on `FAILED`.
  - [ ] `app/graph/graph.py` — replace inline `index_descriptions()` with
        `schedule_index(...)` + `start_warming()`.
  - [ ] `app/tools/registry.py` — `search()` waits while `WARMING`, keyword fallback
        only on `FAILED`.
  - [ ] `app/rag/retriever.py` + `app/commands/session.py` — fold
        `warm_retrieval` into the provider; remove the REPL-only bg call.
  - [ ] Defer-don't-degrade tests (search + memory dedup) + lazy-proxy +
        build_graph-no-embed tests.

- [ ] **Phase 3 — Take the catalog off the path.**
  - [ ] `app/core/model_specs.py` — `_read/_write_disk_catalog`,
        `_spec_to_dict`/`_spec_from_dict`, `_catalog()` disk layer + TTL, timeout
        10→5.
  - [ ] Disk-cache + conservative-fallback tests.

- [ ] **Phase 4 — Paint-before-warm + the honest indicator.**
  - [ ] `app/cli/runner.py` — `_rebuild()` starts the warm early, does not await it.
  - [ ] `app/main.py` — kick the warm in `chat()`; REPL banner shows `(warming…)`.
  - [ ] `app/tui/widgets.py` + `app/tui/app.py` — footer `● warming…`, cleared when
        `is_ready()`.
  - [ ] Indicator-render tests.

- [ ] **Phase 5 — Pre-download, docs, end-to-end verification.**
  - [ ] `app/cli/startup.py` — `ensure_embeddings()` + wire into `__main__`.
  - [ ] CLAUDE.md — note the warm/offline behaviour, `DEEPAGENT_EMBEDDINGS_OFFLINE`,
        and the `startup` pre-download.
  - [ ] Manual before/after timing (cold launch ≤ ~6 s to banner), offline-cached
        launch, first-turn parity vs fully-warmed; `mypy .` + full suite green.
```

