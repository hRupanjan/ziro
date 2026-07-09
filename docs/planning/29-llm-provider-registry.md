# LLM Provider Registry — Pluggable Adapters + Capability Facade Plan

> ## STATUS: PROPOSED — standalone follow-on to the LLM Adapter refactor (2026-07-02)
>
> Continues [`../superpowers/specs/2026-07-02-llm-adapter-design.md`](../superpowers/specs/2026-07-02-llm-adapter-design.md)
> (which centralized every LLM call behind `LLMAdapter`) and
> [`../superpowers/specs/2026-07-03-catalog-provider-filter-design.md`](../superpowers/specs/2026-07-03-catalog-provider-filter-design.md)
> (the `provider` field on `ModelSpec`).
>
> **Full design (rationale + decisions):**
> [`../superpowers/specs/2026-07-07-llm-provider-registry-design.md`](../superpowers/specs/2026-07-07-llm-provider-registry-design.md)
> **Task-by-task TDD execution plan:**
> [`../superpowers/plans/2026-07-07-llm-provider-registry.md`](../superpowers/plans/2026-07-07-llm-provider-registry.md)
>
> Modules live under `packages/ziro-core/src/ziro/llm/` (import package `ziro`;
> `app.llm.*` keeps working via the meta-path alias). Ships **one live provider**
> (OpenRouter, behavior byte-identical) and an **inert `anthropic` reference
> scaffold**; real native providers are added later, drop-in.

---

## Context

The `LLMAdapter` layer (F-adapter, 2026-07-02) put every LLM call behind one
interface, but the layer is still implicitly single-provider in two places:

1. **The capability catalog is OpenRouter-shaped yet consumed generically.**
   `ziro/llm/openrouter_catalog.py` fetches OpenRouter's `/models` list, but
   provider-neutral code reaches straight into it:
   - [`ziro/compaction/window.py`](../../packages/ziro-core/src/ziro/compaction/window.py)
     → `get_context_length` / `get_max_completion_tokens`
   - [`ziro/io/attachments.py`](../../packages/ziro-core/src/ziro/io/attachments.py)
     → `supports_multimodal`
   - the two TUI model pickers ([`app/tui/app.py`](../../app/tui/app.py),
     [`app/tui/screens/info_modals.py`](../../app/tui/screens/info_modals.py))
     → `openrouter_catalog.list_model_ids()` — so the picker always lists
     OpenRouter's models regardless of the active provider.
   A native provider (Anthropic, OpenAI) has a *different* live source (its own
   `/v1/models`), so this coupling blocks adding one. The fix routes every
   capability lookup **and** the model list through a facade that reads each
   provider's own live source (see "Live source of truth").

2. **Connection is hardcoded.**
   [`ziro/core/config.py`](../../packages/ziro-core/src/ziro/core/config.py)
   passes a single `OPENROUTER_BASE_URL` / `OPENROUTER_HEADERS` / `get_api_key()`
   into `build_adapter`. There is no per-provider credential resolution.

3. **`build()` is OpenAI-compat-shaped.** `LLMAdapter.build(*, model, api_key,
   base_url, headers, …)` lies for a native SDK that takes no base URL.

### Goal

Standardize the LLM layer into a **clean registry + normalized interface** so a
new native-SDK provider is *drop-in a folder + one registry line* — no reshaping
of adapters, no touching the consumers. Each provider lives in its own folder;
everything wires from one central `registry.py`.

### Locked decisions (from the design spec)

| Decision | Choice |
|---|---|
| Integration model | **Native SDK per provider** (not a shared OpenAI-compat transport) |
| Pipeline shape | **Clean registry + normalized interface** — no middleware/stage machinery |
| Capability source | **Common `CapabilitySource` protocol, per-provider source**; neutral facade dispatches by provider |
| Deliverable scope | **Reshape OpenRouter + scaffold an inert `anthropic` reference stub** |
| Anthropic stub | Pure developer reference — fully-shaped files, `# WIRE HERE` markers, registry line commented out. Not selectable, not tested functionally |
| Back-compat | Old module paths (`llm.factory`, `llm.openrouter_adapter`) become thin shims; the low-level `llm.openrouter_catalog` client stays put |

---

## Key abstractions

Three small shapes (`ziro/llm/models.py`) are the entire "fill-in-the-blanks"
contract a new provider implements; the registry stores them.

- **`Connection(api_key, base_url|None, headers)`** + **`ConnectionResolver`**
  Protocol (`resolve() -> Connection`) — per-provider credential resolution from
  env, at call time.
- **`CapabilitySource`** Protocol — `list_models` / `context_length` /
  `max_completion_tokens` / `supports_parameter` / `supports_multimodal`, per
  provider, sourced **live** (see the principle below).
- **`GenParams(max_tokens, reasoning_effort, temperature)`** — provider-neutral
  generation params.
- **`ProviderSpec(name, adapter_cls, capabilities, connection, stub=False)`** —
  bundles one provider; the registry's unit.

### Live source of truth (principle)

Every provider's `CapabilitySource` reads from that provider's **own
authoritative source**, TTL-cached, so new models and capability changes
propagate **automatically** — we never hand-maintain a list that drifts:

- **Model list** always live — OpenRouter `/models`, Anthropic `/v1/models`,
  OpenAI `/v1/models`. `list_models()` is the one method every provider sources
  live; the two TUI model pickers ([`app/tui/app.py`](../../app/tui/app.py),
  [`app/tui/screens/info_modals.py`](../../app/tui/screens/info_modals.py)) route
  through `capabilities.list_models(provider)` so they always show the *active
  provider's* models.
- **Per-model capabilities** live where the API exposes them. Anthropic/OpenAI
  models endpoints don't return context-window/max-output → the method returns
  `None` (permissive) or a **clearly-labeled documented fallback** — a static
  value is a last resort for that one datum, never for the model list.
- **The registry** (`_PROVIDERS`) is the source of truth for *which providers
  exist* — distinct from OpenRouter's internal vendor prefixes.

---

## Architecture

```
ziro/llm/
  adapter.py             # LLMAdapter ABC — build() generalized to (model, connection, params, retry_cfg)
  models.py              # NEW — Connection / GenParams / ConnectionResolver / CapabilitySource / ProviderSpec
  connection.py          # NEW — OpenRouterConnection (env → Connection at call time)
  registry.py            # NEW — _PROVIDERS: {name → ProviderSpec}; get_provider(); build_adapter()
  capabilities.py        # NEW — provider-neutral facade (dispatch by provider; lazy registry import)
  providers/
    openrouter/
      __init__.py        # PROVIDER = ProviderSpec(...)
      adapter.py         # OpenrouterAdapter (moved from llm/openrouter_adapter.py)
      catalog.py         # OpenRouterCapabilities — CapabilitySource WRAPPER over the client below
    anthropic/           # inert reference scaffold — NOT registered
      __init__.py        # PROVIDER (stub=True); registry line stays commented
      adapter.py         # AnthropicAdapter skeleton — NotImplementedError + "# WIRE HERE"
      catalog.py         # AnthropicCapabilities — list_models() = # WIRE HERE live /v1/models;
                         #   documented fallback ONLY for context/max (API doesn't expose them)
  openrouter_catalog.py  # UNCHANGED low-level /models client (fetch, ModelSpec, disk cache, accessors)
  factory.py             # deprecated shim → registry.build_adapter
  openrouter_adapter.py  # deprecated shim → providers/openrouter/adapter.OpenrouterAdapter
```

### Why the catalog client is *not* moved (load-bearing)

Six test files monkeypatch `ziro.llm.openrouter_catalog`'s module globals
(`_CATALOG`, `_CATALOG_PATH`, `_CATALOG_TTL_S`, `get_model_spec`,
`list_model_ids`): `test_openrouter_catalog`, `test_startup_perf`,
`test_thinking`, `test_tui`, `test_multimodal`, `test_compaction`. A re-export
shim cannot share those globals, so **the low-level client stays in place** and
`providers/openrouter/catalog.py` is a thin `CapabilitySource` **wrapper** over
it. The facade delegates through the wrapper to the client, so those patches are
observed transparently — the whole refactor lands with **near-zero test churn**
(only two `build()`-helper edits + five monkeypatch-lambda arities).

### Data flow

```
AgentProfile.provider ─┐
                       ▼
config.get_llm(model, …, provider) ──► registry.build_adapter(provider, …)
                                             conn   = spec.connection.resolve()   (env → Connection, call time)
                                             params = GenParams(...)
                                             spec.adapter_cls.build(model, conn, params, retry_cfg) ──► LLMAdapter

compaction / attachments ──► capabilities.get_*(model, provider) ──► _PROVIDERS[provider].capabilities
```

`provider=None` → default (`"openrouter"`) everywhere → byte-identical to today.
Unknown provider → `ValueError` (no silent fallback).

---

## File-level changes

**Create:** `llm/models.py`, `llm/connection.py`, `llm/registry.py`,
`llm/capabilities.py`, `llm/providers/{__init__,openrouter/__init__,
openrouter/adapter,openrouter/catalog,anthropic/__init__,anthropic/adapter,
anthropic/catalog}.py`. Tests: `test_llm_models`, `test_openrouter_capabilities`,
`test_llm_connection`, `test_llm_capabilities`, `test_anthropic_scaffold`.

**Modify:**
- `llm/openrouter_adapter.py` → shim; `llm/factory.py` → shim.
- `core/config.py` — `get_llm`/`get_summary_llm`/`get_reflection_llm` drop
  connection kwargs (registry resolves them); `get_agent_llm` threads
  `profile.provider`.
- `compaction/window.py` — budget math via the facade; trailing `provider=None`
  through the 8 budget functions.
- `io/attachments.py` — `build_human_message(..., provider=None)` via the facade.
- `app/tui/app.py`, `app/tui/screens/info_modals.py` — model pickers list via
  `capabilities.list_models(provider)` (was `openrouter_catalog.list_model_ids()`);
  default provider → OpenRouter → `test_tui` patches still fire.
- Callers thread `provider`: `graph/graph.py` (×2), `runtime/runner.py` (×2),
  `queue/worker.py` (×1).
- Two test helpers (`test_llm_adapter._build`, `test_llm_factory._kwargs`) move to
  `Connection`/`GenParams`; five monkeypatch lambdas gain a trailing `provider=None`.
- `CLAUDE.md` — LLM section documents the registry/providers/capabilities layout.

---

## Integration points

- **`AgentProfile.provider`** already exists (`meta.yaml` / `.agent.md`
  frontmatter → `AgentProfile.provider`, default `None`). No profile change; this
  plan just threads it to the new registry + facade.
- **Config-loader symmetry** — connection resolution is per-provider (each folder
  ships its `ConnectionResolver`), mirroring the per-agent `load_*` fallback
  discipline elsewhere.
- **Streaming/tracing unchanged** — the adapter forwards `RunnableConfig`
  untouched (preserved from the F-adapter design); no LangGraph change.

---

## Risks

- **Catalog global-patching** — mitigated by keeping the client in place (above).
- **`build()` signature change** — touches two adapter/registry test helpers only;
  the transitional `factory.build_adapter` adapts flat kwargs so `config.py` and
  its tests stay green until the registry cutover.
- **Provider threading arity** — five monkeypatch lambdas gain `provider=None`;
  every assertion and `_CATALOG` seed is unchanged.
- **Speculative future-proofing** — compaction/attachments thread `provider` even
  though only OpenRouter runs today; the cost is the five-lambda touch, and it
  removes the rework when the first native provider lands.

---

## Acceptance

- A single-provider (OpenRouter, `provider=None`) run is byte-identical:
  same connection, same catalog, same param gating.
- `build_adapter("openrouter", model=…)` builds an `OpenrouterAdapter`; unknown
  provider raises `ValueError`; `anthropic` is **not** resolvable.
- `capabilities.*(model, provider=None)` == explicit `"openrouter"`; compaction +
  attachments no longer import a provider module.
- `providers/anthropic/` imports cleanly as a copy-me template, ships a static
  capability table, and is not in `_PROVIDERS`.
- `uv run pytest` green (all existing LLM/consumer tests + 5 new test files);
  `uv run mypy .` clean.

---

## Testing

- **Unchanged** (client stays put) — `test_openrouter_catalog`,
  `test_startup_perf`, `test_thinking`, `test_tui`, `test_config`.
- **Monkeypatch-arity touch only** — `test_compaction` (1 lambda), `test_multimodal`
  (4 lambdas).
- **Helper edits** — `test_llm_adapter._build`, `test_llm_factory._kwargs`.
- **New** — `test_llm_models`, `test_openrouter_capabilities`, `test_llm_connection`,
  `test_llm_capabilities`, `test_anthropic_scaffold`.

---

## Phased task checklist

Each task is TDD (failing test → minimal impl → green → commit), fully spelled
out with code in
[`../superpowers/plans/2026-07-07-llm-provider-registry.md`](../superpowers/plans/2026-07-07-llm-provider-registry.md).

- [ ] **1. Normalized types** — `llm/models.py` (`Connection`/`GenParams`/`ProviderSpec` + protocols).
- [ ] **2. OpenRouter capability wrapper** — `providers/openrouter/catalog.py` over the unchanged client.
- [ ] **3. Connection resolver** — `llm/connection.py` (`OpenRouterConnection`, env at call time).
- [ ] **4. Move adapter + normalized `build()`** — `providers/openrouter/adapter.py` + shim + transitional factory.
- [ ] **5. Registry + provider descriptor + config cutover** — `llm/registry.py`, `providers/openrouter/__init__.py`, `factory.py` shim, `config.py`.
- [ ] **6. Capability facade + TUI pickers** — `llm/capabilities.py` (dispatch incl. `list_models`); route `app/tui/app.py` + `app/tui/screens/info_modals.py` to `capabilities.list_models(provider)`.
- [ ] **7. Compaction → facade + thread `provider`** — `compaction/window.py` + callers.
- [ ] **8. Attachments → facade + thread `provider`** — `io/attachments.py` + callers.
- [ ] **9. Inert anthropic scaffold** — `providers/anthropic/*` (unregistered, `stub=True`); `list_models()` is a `# WIRE HERE` live fetch, documented fallback for context/max only.
- [ ] **10. Full verification + docs** — `uv run pytest` + `uv run mypy .` + `CLAUDE.md`.
