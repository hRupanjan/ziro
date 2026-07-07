# LLM Provider Registry — Pluggable Adapters + Capability Facade

**Date:** 2026-07-07
**Status:** Approved design — ready for implementation plan

## Goal

The `LLMAdapter` layer (2026-07-02) centralized every LLM call behind one
interface, but the codebase is still implicitly single-provider: the model
catalog is named and shaped for OpenRouter (`ziro.llm.openrouter_catalog`) yet
consumed *generically* by provider-neutral code (`compaction/window.py`,
`io/attachments.py`), and `core/config.py` hardcodes a single OpenRouter
connection (`OPENROUTER_BASE_URL`, `OPENROUTER_HEADERS`, `get_api_key()`).

Standardize the LLM layer into a **clean registry + normalized interface** so a
new native-SDK provider (Anthropic, OpenAI, Codex, …) is *drop-in a folder +
add one registry line* — no reshaping of adapters, no touching the consumers.
Each provider lives in its own folder; everything is wired from one central
`registry.py`.

This is a structural refactor of the existing OpenRouter path plus an inert
reference scaffold for a second provider. It ships **one live provider**
(OpenRouter, behavior byte-identical to today) and proves the seam.

## Decisions (locked)

| Decision | Choice |
|---|---|
| Integration model | **Native SDK per provider** — each provider is a real adapter over its own SDK (not a shared OpenAI-compatible transport) |
| Pipeline shape | **Clean registry + normalized interface** — no explicit middleware/stage machinery; cross-cutting concerns (retry, tracing) stay as today's wrappers inside the adapter |
| Capability source | **Common `CapabilitySource` protocol, per-provider source** — OpenRouter keeps live `/models` + disk cache; native providers ship a small static table. A neutral `capabilities` facade dispatches by provider |
| Deliverable scope | **Reshape OpenRouter into the new structure + scaffold an inert `anthropic` reference stub** (not wired to any SDK) |
| Anthropic stub | Pure developer-reference skeleton: fully-shaped files, every real SDK touch-point a comment marker, registry line **commented out**. Not selectable, not tested functionally |
| Central location | One `registry.py` holding `_PROVIDERS: dict[str, ProviderSpec]`. Adding a provider = new folder + one line here |
| Back-compat | Old module paths (`llm.factory`, `llm.openrouter_adapter`, `llm.openrouter_catalog`) remain as thin deprecated re-export shims so tests + docs + `app.*` aliases keep working |
| Layout | `A`: `providers/<name>/` subpackage per provider (chosen over flat prefixed files and one-file-per-provider) |

## Architecture

### Folder layout

```
ziro/llm/
  __init__.py            # public API re-exports (LLMAdapter, build_adapter, capabilities)
  adapter.py             # LLMAdapter ABC — normalized call interface (build() generalized, below)
  models.py              # NEW — ProviderSpec, Connection, GenParams dataclasses + protocols
  capabilities.py        # NEW — CapabilitySource protocol + neutral facade (dispatch by provider)
                         #        + shared disk-cache helpers (moved out of openrouter_catalog)
  connection.py          # NEW — per-provider credential/base_url/header resolution from env
  registry.py            # NEW — the ONE central place: _PROVIDERS dict; build_adapter() lives here
  providers/
    __init__.py
    openrouter/
      __init__.py        # exports PROVIDER = ProviderSpec(name, adapter_cls, capabilities, connection)
      adapter.py         # OpenrouterAdapter (moved from llm/openrouter_adapter.py)
      catalog.py         # OpenRouter /models CapabilitySource (moved from llm/openrouter_catalog.py)
    anthropic/           # inert reference scaffold — NOT wired, NOT registered
      __init__.py        # PROVIDER descriptor present; NOT added to _PROVIDERS (commented line)
      adapter.py         # AnthropicAdapter skeleton; SDK calls are comment markers ("WIRE HERE")
      catalog.py         # small static capability table (a few Claude models), no live fetch
  # back-compat shims (thin deprecated re-exports):
  factory.py             # re-exports build_adapter from registry.py
  openrouter_adapter.py  # re-exports OpenrouterAdapter from providers/openrouter/adapter.py
  openrouter_catalog.py  # re-exports the public surface from providers/openrouter/catalog.py
```

### Normalized interfaces (`llm/models.py`)

The three shapes every provider fills in — the "fill-in-the-blanks" contract the
registry stores.

```python
@dataclass(frozen=True)
class Connection:
    api_key: str
    base_url: str | None            # None for native SDKs that take no base_url
    headers: dict[str, str]

class ConnectionResolver(Protocol):
    def resolve(self) -> Connection: ...   # reads env (OPENROUTER_API_KEY / ANTHROPIC_API_KEY / …)

class CapabilitySource(Protocol):
    def context_length(self, model: str) -> int | None: ...
    def max_completion_tokens(self, model: str) -> int | None: ...
    def supports_parameter(self, model: str, parameter: str) -> bool | None: ...
    def supports_multimodal(self, model: str) -> bool | None: ...

@dataclass(frozen=True)
class GenParams:
    max_tokens: int | None = None
    reasoning_effort: str | None = None
    temperature: float | None = None

@dataclass(frozen=True)
class ProviderSpec:
    name: str
    adapter_cls: type[LLMAdapter]
    capabilities: CapabilitySource
    connection: ConnectionResolver
    stub: bool = False              # reserved; anthropic would set True if it were registered
```

### `LLMAdapter.build()` generalization

Today `build()` takes flat `api_key` / `base_url` / `headers` kwargs — an
OpenAI-compatible shape that lies for a native SDK. The registry now resolves a
`Connection` first, then calls:

```python
@classmethod
def build(cls, *, model: str, connection: Connection,
          params: GenParams, retry_cfg: RetryConfig | None = None) -> LLMAdapter: ...
```

`OpenrouterAdapter.build` reads `connection.base_url` / `.headers`; a native
adapter ignores `base_url` and uses only `connection.api_key`. This is the one
interface change — it is what allows a native-SDK adapter to exist without
faking a base URL. The catalog-gated kwargs logic (`max_completion_tokens`,
`reasoning` via `extra_body`, gated by `supports_parameter`) stays inside
`OpenrouterAdapter.build`, unchanged in behavior.

### Central registry (`llm/registry.py`)

```python
from ziro.llm.providers import openrouter  # , anthropic  # uncomment when wired

_PROVIDERS: dict[str, ProviderSpec] = {
    "openrouter": openrouter.PROVIDER,
    # "anthropic": anthropic.PROVIDER,   # uncomment + wire when the SDK adapter is implemented
}
DEFAULT_PROVIDER = "openrouter"

def get_provider(name: str | None) -> ProviderSpec: ...   # unknown → ValueError (no silent fallback)

def build_adapter(provider: str | None, *, model, max_tokens=None,
                  reasoning_effort=None, temperature=None, retry_cfg=None) -> LLMAdapter:
    spec = get_provider(provider)
    conn = spec.connection.resolve()
    return spec.adapter_cls.build(
        model=model, connection=conn,
        params=GenParams(max_tokens, reasoning_effort, temperature),
        retry_cfg=retry_cfg,
    )
```

`build_adapter` keeps a compatible call site for `core/config.py` but no longer
receives `api_key` / `base_url` / `headers` — the registry resolves connection
via the provider's own resolver. Adding a provider is: write the folder, add one
line to `_PROVIDERS`.

### Capability facade (`llm/capabilities.py`)

Neutral module functions that dispatch by provider so no provider-neutral
consumer ever imports a provider module:

```python
def get_context_length(model, provider=None) -> int | None: ...
def get_max_completion_tokens(model, provider=None) -> int | None: ...
def supports_parameter(model, provider, parameter) -> bool | None: ...
def supports_multimodal(model, provider=None) -> bool | None: ...
```

Each resolves `get_provider(provider).capabilities` and delegates.
`provider=None` → `DEFAULT_PROVIDER` (`"openrouter"`), so a single-provider
deployment is **byte-identical** to today. The shared disk-cache machinery
(`_read_disk_catalog` / `_write_disk_catalog` / 24h TTL / JSON (de)serialize)
moves here as generic helpers; OpenRouter's `catalog.py` uses them, static
providers don't.

### Consumers thread `provider`

- `compaction/window.py`: `resolve_context_window(model)` /
  `resolve_output_budget(model, cfg)` gain an optional `provider=None` param;
  callers that have a profile pass `profile.provider`. Default → OpenRouter →
  unchanged result.
- `io/attachments.py`: `build_human_message(text, paths, model, cfg)` gains
  `provider=None`, threaded from the caller's profile.
- `openrouter_adapter.py` (now `providers/openrouter/adapter.py`): its internal
  `supports_parameter` gating calls its own provider's capability source
  directly (it knows it is OpenRouter), not the facade.

### `core/config.py` slims down

`get_llm` / `get_summary_llm` / `get_reflection_llm` / `get_agent_llm` keep
their signatures but stop passing hardcoded `api_key` / `base_url` / `headers`
to `build_adapter` — they pass `provider` + `model` + gen-params only. The
OpenRouter connection constants (`OPENROUTER_BASE_URL`, `OPENROUTER_HEADERS`,
`get_api_key()`) move behind OpenRouter's `ConnectionResolver`, with re-exports
left in `config.py` for back-compat. Net: `config.py` no longer encodes any
OpenRouter-specific connection detail.

### Anthropic reference scaffold (inert)

`providers/anthropic/` ships as a copy-me template so the "add a provider" path
is concrete, but **nothing is connected**:

- `adapter.py` — `AnthropicAdapter(LLMAdapter)` with the full method surface. Each
  real SDK touch-point is a comment marker, e.g.
  `# WIRE HERE: from anthropic import Anthropic; client = Anthropic(api_key=connection.api_key)`.
  Bodies raise `NotImplementedError("anthropic adapter is a scaffold — see WIRE HERE markers")`
  so an accidental call is loud, but the class is never reachable because it is
  not registered.
- `catalog.py` — a small static `CapabilitySource` with a couple of Claude model
  context windows / max-output values, no network.
- `__init__.py` — defines `PROVIDER = ProviderSpec(..., stub=True)` but the
  registry line importing it stays **commented out**. Not selectable, cannot be
  resolved, cannot reach a turn.
- No functional test — only that the reference files import cleanly as a template.

## Data flow

```
AgentProfile.provider ─┐
                       ▼
core/config.get_llm(model, …, provider) ──► registry.build_adapter(provider, …)
                                                   │
                              spec = _PROVIDERS[provider]
                              conn = spec.connection.resolve()   (env → Connection)
                                                   ▼
                              spec.adapter_cls.build(model, conn, GenParams, retry_cfg)
                                                   ▼
                                            LLMAdapter (retry-wrapped Runnable)

compaction / attachments ──► capabilities.get_*(model, provider) ──► _PROVIDERS[provider].capabilities
```

## Migration

1. Create `llm/models.py`, `llm/connection.py`, `llm/capabilities.py`,
   `llm/registry.py`, `llm/providers/__init__.py`.
2. Move `openrouter_adapter.py` → `providers/openrouter/adapter.py` (adapt
   `build()` to the `Connection`/`GenParams` signature); move
   `openrouter_catalog.py` → `providers/openrouter/catalog.py` (wrap its lookups
   in a `CapabilitySource` object; lift disk-cache helpers to `capabilities.py`).
3. Write `providers/openrouter/__init__.py` exporting the `PROVIDER` descriptor +
   its `ConnectionResolver`, which reproduces `get_api_key()` / `OPENROUTER_BASE_URL` /
   `OPENROUTER_HEADERS`. **`resolve()` must read the API key at call time** (not at
   import), preserving the existing "key read at call time" contract that
   `test_config.py` asserts.
4. Point `registry.build_adapter` at the descriptors; leave `llm/factory.py` as a
   thin re-export shim.
5. Leave `llm/openrouter_adapter.py` and `llm/openrouter_catalog.py` as thin
   deprecated re-export shims (keeps the 9 test files + CLAUDE.md + `app.*`
   aliases green).
6. Update the 6 in-package consumers (`core/config.py`, `graph/nodes.py`,
   `compaction/window.py`, `io/attachments.py`, `spec.py`, `agent.py`) to the
   `capabilities` facade / new registry, threading `provider` where a profile is
   in scope.
7. Add the `providers/anthropic/` inert scaffold (unregistered).

## Testing

- **Reuse unchanged** (behavior preserved via shims + preserved `get_llm`) —
  `test_openrouter_catalog.py` (imports `ziro.llm.openrouter_catalog` → shim),
  `test_llm_adapter.py` (imports `OpenrouterAdapter` → shim; monkeypatches
  `ChatOpenAI` at `langchain_openai`, unaffected), `test_multimodal.py`,
  `test_compaction.py`, `test_config.py` (calls the high-level `config.get_llm`,
  not `build_adapter`; its "key read at call time" assertion is preserved by the
  resolver).
- **Rewrite** — `test_llm_factory.py` (title: "Tests for the LLM provider
  registry") moves to the new registry surface: `build_adapter(provider, *,
  model, …)` no longer takes `api_key`/`base_url`/`headers`. The test injects a
  fake `Connection` by monkeypatching OpenRouter's `ConnectionResolver.resolve`,
  so it needs no real env. (This is the one existing test the signature change
  touches — it is the registry's own test and belongs to the new surface.)
- **New** —
  - `test_llm_registry.py`: `get_provider` resolves openrouter; unknown raises;
    `build_adapter` resolves connection + builds an `OpenrouterAdapter`; anthropic
    is *not* resolvable (asserts the commented-out registration).
  - `test_llm_capabilities.py`: facade dispatches to OpenRouter's source;
    `provider=None` == explicit `"openrouter"`; unknown provider raises.
  - `test_llm_connection.py`: OpenRouter resolver reads env → `Connection` with
    the expected base_url/headers.
  - `test_anthropic_scaffold.py`: the reference files import cleanly; the static
    capability table returns values; the adapter is not in `_PROVIDERS`.
- **Behavior parity** — a single-provider (OpenRouter, `provider=None`) run is
  byte-identical to pre-refactor: same connection, same catalog, same gating.

## Non-goals

- No live Anthropic/OpenAI/Codex implementation (the anthropic scaffold is inert
  reference only).
- No middleware/stage pipeline machinery (explicitly rejected in favor of the
  clean registry).
- No change to `AgentProfile`'s existing `provider:` field, `meta.yaml` schema,
  or how a provider is selected — that plumbing already exists.
- No change to LangGraph streaming/tracing (`config` passthrough is preserved by
  the adapter, unchanged from the 2026-07-02 design).

## References

- `docs/superpowers/specs/2026-07-02-llm-adapter-design.md` (the adapter layer
  this builds on)
- `docs/superpowers/specs/2026-07-03-catalog-provider-filter-design.md` (the
  `provider` field on `ModelSpec` / catalog filtering)
