# Multi-Provider Selection + Native Anthropic

**Date:** 2026-07-08
**Status:** Approved design — ready for implementation plan

## Goal

The LLM provider registry (2026-07-07) made providers pluggable, but the product
is still OpenRouter-only end to end: `anthropic` is an inert scaffold, there is
**no global default-provider** (provider is per-agent `meta.yaml provider:` only,
default hardcoded `openrouter`), the setup/settings flow configures OpenRouter
alone, and every env var is `OPENROUTER_*`-prefixed even when the knob is generic.

Deliver a real second provider and a provider-aware setup:

1. **Wire the native Anthropic adapter** (over `langchain_anthropic.ChatAnthropic`)
   and register it.
2. **Global default provider** — a `ZIRO_LLM_PROVIDER` setting that agents without
   a pinned provider fall back to; per-provider API keys and default models.
3. **Provider-first TUI/console flow** — the first-run wizard leads with provider
   selection (provider → key → model → theme → advanced); `/settings` gets a
   provider row.
4. **Provider-scoped vs generic env naming** — provider-specific vars stay
   `<PROVIDER>_*`; cross-provider knobs (reasoning effort, retry) move to `ZIRO_*`,
   back-compat with the old names.

## Decisions (locked)

| Decision | Choice |
|---|---|
| Provider-selection scope | **Global default provider + model + keys.** The existing per-agent `meta.yaml provider:` still overrides the global default (unchanged) |
| Anthropic backing | **`langchain_anthropic.ChatAnthropic`** wrapped exactly like `OpenrouterAdapter` wraps `ChatOpenAI` — `bind_tools`/streaming/tracing/retry for free. Adds a `langchain-anthropic` dependency |
| Wizard flow | **Provider-first**: `provider → key → model → theme → advanced`. Order is load-bearing — Anthropic's `/v1/models` needs the key, so provider+key precede model |
| In-chat switch | **No dedicated `/provider` command.** Provider selection lives in the first-run wizard and the `/settings` provider row; switching applies via the existing `/settings` deferred-rebind path |
| Env persistence | **Per-provider keys/models + a global provider selector.** `ZIRO_LLM_PROVIDER`; `OPENROUTER_API_KEY`/`ANTHROPIC_API_KEY`; `OPENROUTER_MODEL`/`ANTHROPIC_MODEL`. Remembers each provider's key + model |
| Env naming | Provider-specific → `<PROVIDER>_*`; cross-provider → `ZIRO_*`. Renamed generic vars read the old `OPENROUTER_*` name as a fallback so existing `.env` files never break |

## Env naming scheme

| Current | New | Category | Back-compat |
|---|---|---|---|
| — | `ZIRO_LLM_PROVIDER` (default `openrouter`) | generic (new) | n/a |
| `OPENROUTER_REASONING_EFFORT` | `ZIRO_REASONING_EFFORT` | generic — each adapter maps it (OpenRouter `reasoning.effort`, Anthropic `thinking`) | reads old name as fallback |
| `OPENROUTER_MAX_RETRIES` | `ZIRO_MAX_RETRIES` | generic — transport retry | reads old name |
| `OPENROUTER_RETRY_BASE_DELAY` | `ZIRO_RETRY_BASE_DELAY` | generic | reads old name |
| `OPENROUTER_API_KEY` | *(unchanged)* | provider | — |
| `OPENROUTER_MODEL` | *(unchanged)* | provider (OpenRouter default model) | — |
| — | `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` | provider (new) | n/a |
| `OPENROUTER_APP_TITLE` / `_APP_URL` / `_BASE_URL` | *(unchanged)* | provider (OpenRouter headers/URL; Anthropic native SDK needs none) | — |

Rule: **provider-specific → `<PROVIDER>_*`; cross-provider knobs → `ZIRO_*`**
(matching the existing `ZIRO_HOME` / `ZIRO_WORKSPACE` namespace). `.env.example` is
rewritten into `ZIRO_*` / OpenRouter / Anthropic / Langfuse sections.

## Architecture

### 1. Config layer — global default provider

The one behavioral change: today the default (no per-agent pin) is hardcoded
`openrouter`; now it is `get_default_provider()`.

- **`ziro/state/env_store.py`** (config-free, the shared low-level home for the
  provider→env mapping both the wizard and config need):
  - `DEFAULT_PROVIDER_ENV = "ZIRO_LLM_PROVIDER"`.
  - `PROVIDER_ENV: dict[str, dict[str, str]] = {`
    `"openrouter": {"key": "OPENROUTER_API_KEY", "model": "OPENROUTER_MODEL"},`
    `"anthropic": {"key": "ANTHROPIC_API_KEY", "model": "ANTHROPIC_MODEL"}}`.
  - `USER_ENV_KEYS` gains `ZIRO_LLM_PROVIDER`, `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`
    (so the wizard may author them). `ZIRO_REASONING_EFFORT` too (advanced).
  - `api_key_present(provider: str | None = None) -> bool` — provider defaults to
    `os.getenv(DEFAULT_PROVIDER_ENV, "openrouter")`; checks `PROVIDER_ENV[provider]["key"]`
    in `os.environ` (after `load_env_layers()`).
- **`ziro/core/config.py`**:
  - `PROVIDER_DEFAULT_MODEL = {"openrouter": "google/gemini-2.5-flash-lite",`
    `"anthropic": "claude-sonnet-5"}` — bootstrap fallbacks only (the live catalog is
    authoritative; the wizard writes the real `*_MODEL`).
  - `get_default_provider() -> str` → `os.getenv("ZIRO_LLM_PROVIDER", "openrouter")`,
    coerced to `"openrouter"` if it names a provider not in `PROVIDER_ENV` (a typo'd
    value must degrade, never crash a launch).
  - `get_default_model(provider: str | None = None) -> str` → `provider = provider or
    get_default_provider()`; `os.getenv(PROVIDER_ENV[provider]["model"],
    PROVIDER_DEFAULT_MODEL[provider])`. (Existing no-arg callers get the default
    provider's model — behavior-identical when the default is openrouter.)
  - `provider_api_key(provider: str) -> str` → `os.getenv(PROVIDER_ENV[provider]["key"], "")`.
  - `PROVIDER_ENV` / `PROVIDER_DEFAULT_MODEL` lookups use `.get(provider, <openrouter
    entry>)` so an unknown provider name never raises `KeyError`.
    `get_api_key()` stays as-is (OpenRouter's key — `OpenRouterConnection.resolve()`
    depends on it).
  - `get_reasoning_effort_default()` → `ZIRO_REASONING_EFFORT` ‖ `OPENROUTER_REASONING_EFFORT`.
  - `load_retry_config()` → `ZIRO_MAX_RETRIES` ‖ `OPENROUTER_MAX_RETRIES`,
    `ZIRO_RETRY_BASE_DELAY` ‖ `OPENROUTER_RETRY_BASE_DELAY`.
  - **`get_agent_llm(profile, …)`** resolves `provider = profile.provider or
    get_default_provider()` and, when the model is unpinned, `profile.model or
    get_default_model(provider)`. Passes the resolved `provider` to `get_llm`.
    (`get_llm`'s own `provider=None` still means "default" via the registry, but
    `get_agent_llm` now resolves it explicitly so the model matches the provider.)
- **`ziro/llm/registry.py`** — `available_providers() -> list[str]`: sorted names of
  registered, non-stub providers. Torch-free (reads `_PROVIDERS`), for the picker.

The registry / capabilities / adapter layers are otherwise unchanged (still
torch-free per 2026-07-07). The per-agent `meta.yaml provider:` override path is
untouched.

### 2. Anthropic adapter

- **`ziro/llm/providers/anthropic/adapter.py`** — `AnthropicAdapter(LLMAdapter)`
  wrapping `langchain_anthropic.ChatAnthropic`, structurally identical to
  `OpenrouterAdapter`: retry applied once at construction / re-applied on
  `bind_tools`; `invoke`/`ainvoke`/`stream`/`astream`/`bind_tools` delegate to the
  retry-wrapped Runnable; `model` property; `context_window`/`max_output_tokens`/
  `supports` delegate to the anthropic catalog. `ChatAnthropic` is imported
  **function-locally in `build()`** (mirrors `ChatOpenAI` in the openrouter
  adapter), so the SDK loads only when a turn builds an adapter.
  - **`max_tokens` is required by Anthropic.** `build()`: `max_tokens =
    params.max_tokens or get_max_completion_tokens(model) or 4096` — always send a
    positive value.
  - **Reasoning → thinking.** When `params.reasoning_effort` is set and not `off`/`""`,
    pass `thinking={"type": "enabled", "budget_tokens": B}` where `B` maps
    `low→1024, medium→4096, high→16384`; ensure `max_tokens > B` (bump `max_tokens`
    to `B + 1024` if needed — Anthropic requires it). Off/empty → no `thinking`.
  - `temperature` passed through when set. **Note:** Anthropic disallows
    `temperature` together with `thinking`; when thinking is enabled, drop
    `temperature`.
- **`ziro/llm/providers/anthropic/catalog.py`** — wire `list_models()` to fetch
  `GET https://api.anthropic.com/v1/models` live (`x-api-key: ANTHROPIC_API_KEY`,
  `anthropic-version: 2023-06-01`), returning `[m["id"] for m in data]`, TTL-cached
  (24h) to its own `anthropic_model_catalog.json` under the user data dir, network-
  guarded (no key / offline → the `_FALLBACK` keys, never crash). `_FALLBACK`
  remains the documented source for `context_length`/`max_completion_tokens` (the
  API does not expose them). `supports_multimodal → True`; `supports_parameter`
  returns `True` for `max_tokens` and `reasoning`, else `None`.
- **`ziro/llm/providers/anthropic/connection.py`** — unchanged (`ANTHROPIC_API_KEY`,
  `base_url=None`).
- **`ziro/llm/providers/anthropic/__init__.py`** — `stub=False` (the `adapter_loader`
  thunk is already lazy).
- **`ziro/llm/registry.py`** — uncomment `from ziro.llm.providers import anthropic`
  and the `"anthropic": anthropic.PROVIDER` line. Now registered/selectable.
- **`packages/ziro-core/pyproject.toml`** — add `langchain-anthropic` (pinned to a
  version compatible with the pinned `langchain-openai~=1.3.0` / langchain-core).

### 3. Wizard + `/settings` provider flow

- **`app/tui/screens/wizard.py`** — `WIZARD_SECTIONS = ("provider", "key", "model",
  "theme", "advanced")`.
  - **provider** section — `OptionList` of `registry.available_providers()`
    (torch-free). Selecting persists `ZIRO_LLM_PROVIDER` and sets `self._provider`
    (used by the later sections). Pre-selects the current `get_default_provider()`.
  - **key** section — provider-aware: title/hint name the provider; persists to
    `PROVIDER_ENV[self._provider]["key"]`. Validation via `check_provider_key(
    self._provider, key)` (below). The "current key" hint reads the provider's key.
  - **model** section — `_load_model_ids()` becomes `_load_model_ids(provider)` →
    `capabilities.list_models(provider)`; persists to
    `PROVIDER_ENV[self._provider]["model"]`. Filter-as-you-type + custom id
    (unchanged from the 2026-07-08 live-models work).
  - `self._provider` initialises to `get_default_provider()` in `__init__` so a
    single-section `WizardScreen(("model",))` (from `/settings`) still targets the
    right provider.
- **`app/onboarding/validate.py`** — generalize `check_openrouter_key(key)` to
  `check_provider_key(provider, key) -> Literal["ok","invalid","network"]`:
  openrouter keeps its existing check; anthropic does `GET /v1/models` with the key
  (200 → ok, 401 → invalid, else network). `check_openrouter_key` kept as a thin
  wrapper for back-compat.
- **`app/onboarding/flow.py`** — `build_initial_state` already computes
  `key_present` via `api_key_present()`; make that call provider-aware (the default
  provider's key). No `Step` change — the wizard owns its own sections; `Step.WIZARD`
  is unchanged.
- **`app/tui/screens/wizard.py::SettingsScreen`** — `_SETTINGS_ROWS` gains a
  `provider` row → `WizardScreen(("provider", "key", "model"))` (switching provider
  re-does its key + model). The existing `key`/`model` rows target the current
  default provider (their single-section wizards read `self._provider =
  get_default_provider()`). Dismissed section name drives the existing deferred
  rebind.
- **Console parity — `app/onboarding/prompts.py`** — the console wizard renderer
  adds the matching **provider** prompt before key, mirroring the TUI section order,
  and its key/model prompts become provider-aware (same `PROVIDER_ENV` +
  `check_provider_key` + `list_models(provider)`). The two renderers must never
  disagree on what is asked (F28 invariant).

### 4. Data flow

```
Wizard/Settings: pick provider ─► persist ZIRO_LLM_PROVIDER
                 enter key      ─► persist <PROVIDER>_API_KEY (check_provider_key)
                 pick model     ─► persist <PROVIDER>_MODEL   (capabilities.list_models(provider))

Turn:  AgentProfile(provider=None, model=None)
         └─ config.get_agent_llm:
              provider = profile.provider or get_default_provider()   # ZIRO_LLM_PROVIDER
              model    = profile.model    or get_default_model(provider)
              build_adapter(provider, model=…, reasoning_effort=ZIRO_REASONING_EFFORT, …)
                 └─ registry: PROVIDER.connection.resolve() → <PROVIDER>_API_KEY
                              PROVIDER.adapter_loader().build(model, connection, params)
```

## Migration / back-compat

- Existing `.env` with only `OPENROUTER_*` keeps working: `ZIRO_LLM_PROVIDER`
  defaults to `openrouter`; renamed generic vars fall back to their old
  `OPENROUTER_*` names; `OPENROUTER_MODEL`/`OPENROUTER_API_KEY` unchanged.
- `get_default_model()` with no arg is behavior-identical while the default provider
  is openrouter (returns `OPENROUTER_MODEL`).
- Agents pinning `meta.yaml provider:` are unaffected.
- `check_openrouter_key` remains as a wrapper so any external caller keeps working.

## Testing

- **`tests/test_anthropic_adapter.py`** — mirror `test_llm_adapter.py`'s
  OpenrouterAdapter tests, monkeypatching `ChatAnthropic` at
  `langchain_anthropic.ChatAnthropic`: `build` returns an `AnthropicAdapter`;
  `max_tokens` fallback fires when unset; reasoning-effort → `thinking` budget
  mapping (+ `max_tokens > budget`, temperature dropped); `invoke`/`stream`/
  `bind_tools` forward; retry wrap toggles; `context_window`/`supports` read the
  catalog. Anthropic is now **in** `_PROVIDERS`.
- **`tests/test_anthropic_catalog.py`** — `list_models` live-fetch parses
  `/v1/models` (mock `httpx.get`); no-key/offline → `_FALLBACK` keys; disk-cache
  round-trip; `context_length`/`max_completion_tokens` from `_FALLBACK`.
- **`tests/test_config.py`** (extend) — `get_default_provider` (env + default);
  `get_default_model(provider)` per provider; `provider_api_key`; reasoning + retry
  back-compat (`ZIRO_*` set wins, `OPENROUTER_*` fallback); `get_agent_llm` uses the
  global default provider when the profile pins none, and the model matches the
  provider.
- **`tests/test_llm_factory.py`** (extend) — `available_providers()` returns
  `["anthropic", "openrouter"]` sorted; `build_adapter("anthropic", …)` builds an
  `AnthropicAdapter` (fake `ChatAnthropic`).
- **`tests/test_onboarding_screens.py`** (extend) — the provider→key→model wizard
  flow persists to the right env keys (offline: the autouse `_load_model_ids` stub +
  a `check_provider_key` stub); the `/settings` provider row opens the
  provider→key→model sub-wizard.
- **`tests/test_instant_tui.py`** — extend `test_resolving_a_provider_is_torch_free`
  to also resolve `anthropic` (registered but lazy → still torch-free).
- **`.env.example`** rewritten (doc deliverable, no test).

## Non-goals

- No dedicated in-chat `/provider` command (setup + `/settings` only).
- No per-provider *base URL* / custom-endpoint config beyond what exists.
- No third provider; the registry stays "add a folder + one line" for the next one.
- No change to the per-agent `meta.yaml provider:` mechanism or the registry /
  capabilities / adapter contracts (2026-07-07), beyond registering anthropic and
  adding `available_providers()`.

## References

- `docs/superpowers/specs/2026-07-07-llm-provider-registry-design.md` (the registry
  + capability facade this builds on; the anthropic scaffold + `adapter_loader`).
- `docs/superpowers/specs/2026-07-04-first-run-onboarding-design.md` (the wizard /
  flow / console-parity model being extended).
