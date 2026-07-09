# LLM Provider Registry — Pluggable Adapters + Capability Facade

**Date:** 2026-07-07
**Status:** Implemented, then cleaned up (see amendment)

> **Post-implementation amendment (2026-07-07).** This spec kept the low-level
> `openrouter_catalog.py` client at the top of `llm/` and left `factory.py` /
> `openrouter_adapter.py` as deprecated re-export shims — a *migration-convenience*
> choice to avoid updating test monkeypatch targets, not a clean-architecture one.
> A follow-up cleanup **superseded those two decisions**: the shims were removed
> (all importers repointed to `ziro.llm.registry` / `ziro.llm.providers.openrouter.adapter`),
> and the OpenRouter `/models` client was **moved into its folder**
> (`providers/openrouter/catalog.py`, merged with the `CapabilitySource` wrapper),
> with `OpenRouterConnection` likewise moved to `providers/openrouter/connection.py`
> (and `AnthropicConnection` to `providers/anthropic/connection.py`). The ~10 test
> files that patch the catalog's module globals were updated to the new path. End
> state: the top `llm/` level holds only cross-provider infrastructure
> (`adapter`/`models`/`registry`/`capabilities`); everything provider-specific is
> self-contained under `providers/<name>/`. Sections below that say the client
> "stays put" or that shims "remain" describe the as-shipped intermediate state,
> not the final one.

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
| Capability source | **Common `CapabilitySource` protocol, per-provider source, LIVE.** Each provider reads from its own authoritative source (OpenRouter `/models`, Anthropic `/v1/models`, …), TTL-cached, so new models/capabilities propagate automatically — never a hand-maintained list that drifts. A neutral `capabilities` facade dispatches by provider. Static values are a last-resort fallback only for a datum a provider's API doesn't expose |
| Model listing | `CapabilitySource.list_models()` — the provider's **own** model list, live from its source. The two TUI model pickers route through the facade (`capabilities.list_models(provider)`) instead of calling OpenRouter directly |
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
  capabilities.py        # NEW — CapabilitySource protocol + neutral facade (dispatch by provider);
                         #        pure dispatch — the OpenRouter disk cache stays in openrouter_catalog
  connection.py          # NEW — per-provider credential/base_url/header resolution from env
  registry.py            # NEW — the ONE central place: _PROVIDERS dict; build_adapter() lives here
  providers/
    __init__.py
    openrouter/
      __init__.py        # exports PROVIDER = ProviderSpec(name, adapter_cls, capabilities, connection)
      adapter.py         # OpenrouterAdapter (moved from llm/openrouter_adapter.py)
      catalog.py         # OpenRouterCapabilities — CapabilitySource WRAPPER over the low-level
                         #   ziro.llm.openrouter_catalog client (which STAYS PUT, see note)
    anthropic/           # inert reference scaffold — NOT wired, NOT registered
      __init__.py        # PROVIDER descriptor present; NOT added to _PROVIDERS (commented line)
      adapter.py         # AnthropicAdapter skeleton; SDK calls are comment markers ("WIRE HERE")
      catalog.py         # AnthropicCapabilities — live model list via # WIRE HERE (/v1/models);
                         #   documented fallback ONLY for context/max (API doesn't expose them)
  openrouter_catalog.py  # UNCHANGED — the low-level OpenRouter /models client (fetch, ModelSpec,
                         #   disk cache, accessors). Kept in place because 6 test files monkeypatch
                         #   its module globals (_CATALOG, _CATALOG_PATH, get_model_spec, …); moving
                         #   it would break those patches. providers/openrouter/catalog.py wraps it.
  # back-compat shims (thin deprecated re-exports):
  factory.py             # re-exports build_adapter from registry.py
  openrouter_adapter.py  # re-exports OpenrouterAdapter from providers/openrouter/adapter.py
```

> **Catalog layering (why it is not "moved"):** the OpenRouter capability path is
> two layers — a low-level **client** (`llm/openrouter_catalog.py`: the `/models`
> fetch, `ModelSpec`, disk cache, module-level accessors) and a thin
> **CapabilitySource adapter** (`providers/openrouter/catalog.py`) that implements
> the protocol by delegating to the client. Only the adapter layer is new; the
> client stays where it is so the 6 test files that patch its globals keep working
> untouched, and the facade — delegating through the adapter to the client —
> observes those patches transparently.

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
    def list_models(self) -> list[str]: ...          # the provider's own model list, live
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

### Live source of truth (principle)

Every provider's `CapabilitySource` reads from that provider's **own
authoritative source**, cached with a TTL, so new models and capability changes
propagate **automatically** — we never hand-maintain a model list or capability
value that would drift out of sync:

- **Model list** always comes live from the provider — OpenRouter via `/models`
  (already TTL/disk-cached), Anthropic via `/v1/models`, OpenAI via `/v1/models`,
  etc. `list_models()` is the one method every provider must source live.
- **Per-model capabilities** come live wherever the provider's API exposes them.
  Some don't: neither Anthropic's nor OpenAI's models endpoint returns a context
  window or max-output. For a datum with **no live source**, the method returns
  `None` (permissive/unknown, same convention as OpenRouter today) or a
  **clearly-marked documented fallback** — a static value is the *last resort for
  that one datum only*, never the mechanism for the model list.
- **The registry** (`_PROVIDERS`) is the source of truth for *which providers
  exist* — distinct from OpenRouter's internal vendor prefixes
  (`list_providers()` returns `anthropic/…`, `openai/…` *within* OpenRouter's
  catalog, which is not the registry's provider set). The two must not be
  conflated.

This is why the OpenRouter client's live-fetch + 24h disk cache stays exactly as
is, and why the anthropic scaffold's real integration point is a **live fetch**
(`# WIRE HERE`), not a baked-in list.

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
def list_models(provider=None) -> list[str]: ...          # the active provider's live model list
def get_context_length(model, provider=None) -> int | None: ...
def get_max_completion_tokens(model, provider=None) -> int | None: ...
def supports_parameter(model, provider, parameter) -> bool | None: ...
def supports_multimodal(model, provider=None) -> bool | None: ...
```

Each resolves `get_provider(provider).capabilities` and delegates to that
provider's `CapabilitySource`. `provider=None` → `DEFAULT_PROVIDER`
(`"openrouter"`), so a single-provider deployment is **byte-identical** to today.
The facade is pure dispatch — no disk cache, no fetch. The OpenRouter live-fetch +
24h disk cache stays inside `llm/openrouter_catalog.py` (it caches OpenRouter's
`/models` specifically); each other provider owns its own live source + cache.

The two TUI model pickers ([`app/tui/app.py`](app/tui/app.py),
[`app/tui/screens/info_modals.py`](app/tui/screens/info_modals.py)) call
`capabilities.list_models(provider)` instead of
`openrouter_catalog.list_model_ids()` — so the picker always lists the *active
provider's* models from *its* source. For OpenRouter (default) the facade
delegates to the unchanged `list_model_ids()`, so `test_tui`'s patches of
`openrouter_catalog.list_model_ids` still fire through the delegation.

`capabilities.py` imports the registry lazily inside each function
(`from ziro.llm.registry import get_provider`) to avoid an import cycle
(registry → providers → catalog; catalog does not import capabilities).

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
`get_api_key()`) stay defined in `config.py` but are now consumed only by
OpenRouter's `ConnectionResolver` (`connection.py` imports them at `resolve()`
time). Net: `build_adapter` no longer receives OpenRouter connection kwargs, and
no other provider's path touches `config.py`'s OpenRouter constants — they are
one provider's connection detail, read through that provider's resolver.

### Anthropic reference scaffold (inert)

`providers/anthropic/` ships as a copy-me template so the "add a provider" path
is concrete, but **nothing is connected**:

- `adapter.py` — `AnthropicAdapter(LLMAdapter)` with the full method surface. Each
  real SDK touch-point is a comment marker, e.g.
  `# WIRE HERE: from anthropic import Anthropic; client = Anthropic(api_key=connection.api_key)`.
  Bodies raise `NotImplementedError("anthropic adapter is a scaffold — see WIRE HERE markers")`
  so an accidental call is loud, but the class is never reachable because it is
  not registered.
- `catalog.py` — an `AnthropicCapabilities(CapabilitySource)` whose **real
  integration point is a live fetch**, per the source-of-truth principle. Its
  `list_models()` carries `# WIRE HERE: GET https://api.anthropic.com/v1/models`
  (the provider's own live model list). Because Anthropic's models endpoint does
  **not** expose context-window / max-output, those two methods use a small,
  clearly-labeled **documented fallback table** (the only place a static value is
  acceptable — a datum with no live source); `supports_parameter` returns `None`
  (permissive/unknown) and `supports_multimodal` returns `True` (Claude models take
  image input; refine per-model when wiring for real). While inert (no SDK/network),
  `list_models()` returns the fallback
  table's keys behind the `# WIRE HERE`, so a developer sees exactly where the live
  call goes. This is the reference for the **live-first** pattern, not a
  static-table pattern.
- `__init__.py` — defines `PROVIDER = ProviderSpec(..., stub=True)` but the
  registry line importing it stays **commented out**. Not selectable, cannot be
  resolved, cannot reach a turn.
- No functional test — only that the reference files import cleanly as a template
  and the fallback table returns values.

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

1. Create `llm/models.py`, `llm/providers/__init__.py`,
   `llm/providers/openrouter/__init__.py`.
2. Add `providers/openrouter/catalog.py` — `OpenRouterCapabilities` implementing
   the `CapabilitySource` protocol (incl. `list_models()` → `list_model_ids()`) by
   delegating to the **unchanged** `ziro.llm.openrouter_catalog` client; export
   `CAPABILITIES`. (The client is not moved — see the "Catalog layering" note.)
3. Add `llm/connection.py` + OpenRouter `ConnectionResolver`, which reproduces
   `get_api_key()` / `OPENROUTER_BASE_URL` / `OPENROUTER_HEADERS`. **`resolve()`
   must read the API key at call time** (not at import), preserving the "key read
   at call time" contract `test_config.py` asserts.
4. Move `openrouter_adapter.py` → `providers/openrouter/adapter.py`, adapting
   `build()` to `(model, connection, params, retry_cfg)`. Its internal capability
   calls import from the unchanged `ziro.llm.openrouter_catalog` client (so
   `test_llm_adapter`'s `_CATALOG` patches keep working). Leave a thin deprecated
   re-export shim at `llm/openrouter_adapter.py`.
5. Write `providers/openrouter/__init__.py` exporting
   `PROVIDER = ProviderSpec(name="openrouter", adapter_cls=OpenrouterAdapter,
   capabilities=CAPABILITIES, connection=OpenRouterConnection())`.
6. Add `llm/registry.py` (`_PROVIDERS`, `get_provider`, new `build_adapter`
   resolving connection); repoint `llm/factory.py` as a thin re-export shim; update
   `core/config.py`'s `get_llm`/`get_summary_llm`/`get_reflection_llm` to call
   `build_adapter` with `provider`+`model`+gen-params (no connection kwargs).
7. Add `llm/capabilities.py` (facade, lazy registry import) — incl.
   `list_models(provider=None)`.
8. Migrate the capability consumers (`compaction/window.py`, `io/attachments.py`)
   to the facade, threading an optional `provider` from callers
   (`core/config.py::get_agent_llm`, `runtime/runner.py`, `queue/worker.py`,
   `graph/graph.py`). `graph/nodes.py`, `spec.py`, `agent.py` only import symbols
   from `ziro.llm` (no capability-lookup logic) — update their import paths if
   needed, no behavior change.
9. Route the two TUI model pickers (`app/tui/app.py`,
   `app/tui/screens/info_modals.py`) from `openrouter_catalog.list_model_ids()` to
   `capabilities.list_models(provider)` — default provider → OpenRouter → the
   facade delegates to the unchanged `list_model_ids()`, so `test_tui`'s patches
   still fire and behavior is byte-identical.
10. Add the `providers/anthropic/` inert scaffold (unregistered), with
    `list_models()` as a `# WIRE HERE` live fetch and a documented fallback for
    context/max only.

## Testing

- **Reuse unchanged** (the low-level `openrouter_catalog` client stays put, so
  every test that patches its globals keeps working; the facade delegates through
  to it, observing the patches transparently) —
  `test_openrouter_catalog.py`, `test_startup_perf.py`, `test_thinking.py`,
  `test_tui.py` (all patch `ziro.llm.openrouter_catalog.*` — untouched),
  `test_config.py` (calls high-level `config.get_llm`; its "key read at call time"
  assertion is preserved by the resolver).
- **Monkeypatch-arity touch only** — `test_compaction.py` and `test_multimodal.py`
  keep every assertion and every `_CATALOG`/`get_model_spec` seed, but the
  monkeypatch *lambdas* that stand in for a capability lookup gain a trailing
  `provider=None` to match the newly-threaded signature: `test_compaction.py`'s
  `window._lookup_openrouter_window` stub (1 line) and `test_multimodal.py`'s four
  `ziro.io.attachments.supports_multimodal` stubs (4 lines). No behavior change.
- **Update the construction helper only** (the two tests that call `build()` /
  `build_adapter()` directly — both are the adapter/registry's own tests and must
  track the new surface). The individual test bodies are unchanged:
  - `test_llm_adapter.py` — its `_build(**kw)` helper switches from flat
    `api_key`/`base_url` kwargs to `connection=Connection(...)` + `params=GenParams(...)`.
  - `test_llm_factory.py` — its `_kwargs()` helper drops `api_key`/`base_url`;
    the test injects a fake `Connection` by monkeypatching OpenRouter's
    `ConnectionResolver.resolve`, so it needs no real env.
- **New** —
  - `test_llm_registry.py`: `get_provider` resolves openrouter; unknown raises;
    `build_adapter` resolves connection + builds an `OpenrouterAdapter`; anthropic
    is *not* resolvable (asserts the commented-out registration).
  - `test_llm_capabilities.py`: facade dispatches to OpenRouter's source;
    `provider=None` == explicit `"openrouter"`; `list_models()` returns the
    (seeded) catalog's ids; unknown provider raises.
  - `test_openrouter_capabilities.py`: `OpenRouterCapabilities.list_models()` +
    the four per-model methods delegate to the (monkeypatched) client.
  - `test_llm_connection.py`: OpenRouter resolver reads env → `Connection` with
    the expected base_url/headers.
  - `test_anthropic_scaffold.py`: the reference files import cleanly; the fallback
    table returns context/max values; `list_models()` returns its keys while inert;
    the adapter is not in `_PROVIDERS`.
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
