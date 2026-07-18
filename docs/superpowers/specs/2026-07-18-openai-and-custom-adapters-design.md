# OpenAI provider + custom adapters — design

**Date:** 2026-07-18
**Status:** approved (brainstorming)

## Goal

Two capabilities for the `ziro` TUI provider/adapter surface:

1. A first-class **`openai`** provider (api.openai.com), selectable like `openrouter` / `anthropic`.
2. **Custom adapters** — a user defines a provider under a **label** by picking an
   adapter *style* (`openai` or `anthropic`) and filling connection info
   (`base_url`, `api_key`, `extra_headers`, model list). The label namespaces the
   custom env vars and the custom models.

Both are additive. No graph or `AgentState` change. Every existing provider path
stays byte-identical when no custom provider is defined.

## Background (current shape)

- Providers are a static dict `_PROVIDERS` in `ziro/llm/registry.py`
  (`openrouter`, `anthropic`), each a `ProviderSpec(name, adapter_loader,
  capabilities, connection, stub)`. `available_providers()` (non-stub names) is what
  the wizard/console provider picker lists. `build_adapter(provider, ...)` resolves
  the connection and calls `adapter_loader().build(model, connection, params, retry_cfg)`.
- `Connection(api_key, base_url, headers)` (`ziro/llm/models.py`) already carries
  everything a custom endpoint needs. `OpenrouterAdapter.build` already forwards
  `base_url` + `default_headers` to `ChatOpenAI`.
- `AnthropicAdapter.build` currently **ignores** `connection.base_url` /
  `connection.headers` (native-SDK path).
- Per-provider env names live in `PROVIDER_ENV` (`ziro/state/env_store.py`):
  `{provider: {"key": "<X>_API_KEY", "model": "<X>_MODEL"}}`, a static dict.
  `USER_ENV_KEYS` whitelists what the wizard may author.
- Wizard `WIZARD_SECTIONS = ("provider","key","model","theme","advanced")`
  (`app/tui/screens/wizard.py`); the `advanced` section is the existing pattern for
  several free-text connection fields on one screen. Console mirror in
  `app/onboarding/prompts.py::_wizard_console`.

## Part A — native `openai` provider

Mirror the `anthropic` provider folder exactly.

New folder `packages/ziro-core/src/ziro/llm/providers/openai/`:

- **`adapter.py`** — `OpenAIAdapter(LLMAdapter)`. `build()` imports `ChatOpenAI`
  function-locally; constructs
  `ChatOpenAI(model=, api_key=SecretStr(connection.api_key), base_url=connection.base_url,
  default_headers=connection.headers or {}, **kwargs)`. Param gating (`max_tokens`,
  `temperature`, `reasoning`) via this provider's own `catalog.supports_parameter`.
  (Effectively `OpenrouterAdapter` without the OpenRouter-catalog coupling.)
- **`catalog.py`** — `OpenAICapabilities(CapabilitySource)` + `CAPABILITIES`.
  `list_models` fetches `GET /v1/models` (ids only), disk-cached
  `~/.ziro/openai_model_catalog.json` (24h TTL). `context_length` /
  `max_completion_tokens` read a hardcoded `_FALLBACK` dict (the API doesn't expose
  them) — same pattern as `providers/anthropic/catalog.py`.
- **`connection.py`** — `OpenAIConnection.resolve()` reads `OPENAI_API_KEY` and
  optional `OPENAI_BASE_URL` (default `None` → SDK default) at call time.
- **`__init__.py`** — `_load_adapter()` thunk + module-level
  `PROVIDER = ProviderSpec(name="openai", adapter_loader=_load_adapter,
  capabilities=CAPABILITIES, connection=OpenAIConnection(), stub=False)`.

Wiring (one line / one entry each):

- `registry._PROVIDERS` gains `"openai": openai.PROVIDER`.
- `env_store.PROVIDER_ENV` gains `"openai": {"key": "OPENAI_API_KEY", "model": "OPENAI_MODEL"}`.
  Derived key/model/tier vars auto-flow into `USER_ENV_KEYS`.
- `config.PROVIDER_DEFAULT_MODEL` gains an `openai` bootstrap default.
- `capabilities.provider_of_model` heuristic: `gpt-*` / `o<N>*` id → `openai`.
- `onboarding/validate._CHECK` gains an `openai` key-validation entry.

No wizard/console UI code change — the provider auto-appears in `available_providers()`.

## Part B — custom adapters (dynamic, label-namespaced)

### Storage

- **`~/.ziro/custom_providers.json`** — `{ "<label>": {style, base_url, headers, models} }`
  where `style ∈ {"openai","anthropic"}`, `headers: dict[str,str]`,
  `models: list[str]`. Structured config only; **no secret in this file.**
- **`.env`** — `<LABEL>_API_KEY` (secret) and `<LABEL>_MODEL` (default model). The
  label namespaces both; e.g. label `acme` → `ACME_API_KEY`, `ACME_MODEL`.

### Registration

New module `packages/ziro-core/src/ziro/llm/custom.py`:

- `load_custom_providers() -> dict[str, CustomProviderSpec]` — reads the JSON,
  tolerant (missing/malformed file → `{}`, never raises; a bad entry is skipped with
  a warning).
- `register_custom_providers(providers: dict) -> None` — called from
  `registry.py` at import (after the two static entries). For each label builds a
  `ProviderSpec`:
  - `name = label`.
  - `adapter_loader` → the native **openai** adapter (style `openai`) or native
    **anthropic** adapter (style `anthropic`). No duplicate adapters.
  - `connection` → `CustomConnection(label, base_url, headers)` whose `resolve()`
    reads `<LABEL>_API_KEY` from env at call time and returns
    `Connection(api_key, base_url, headers)`.
  - `capabilities` → `StaticCapabilities(models)` — `list_models` returns the JSON
    list; `supports_parameter` returns `True` (permissive — custom endpoints have
    no guaranteed `/models`, params sent as-is and the endpoint 400s if
    unsupported); `context_length` / `max_completion_tokens` return a conservative
    default. `ponytail:` static caps; add a live `/models` probe only if a user
    needs real gating.

A label collision with a built-in provider name is rejected at save time (Part C)
and skipped at load time.

### One-line adapter fix

`AnthropicAdapter.build` forwards `base_url` / `default_headers` **when present**
(`ChatAnthropic` accepts both). No-op for the native `anthropic` provider (both
`None`/empty), so anthropic-style custom providers work through the same adapter.

### env helper

`env_store.provider_env(provider) -> {"key","model"}` — returns the static
`PROVIDER_ENV` entry for a built-in, else derives `<UPPER>_API_KEY` / `<UPPER>_MODEL`
for a dynamic label. Call sites that index `PROVIDER_ENV[provider]` (config,
wizard `_model_env_var`, prompts) route through this helper so custom labels resolve.
`available_providers()` lists custom labels automatically (they're in `_PROVIDERS`).

`provider_of_model` returns `None` for a custom model id — the existing
provider-first coupling backstop already handles a `None` (provider decides, model
follows), so no special case is needed.

## Part C — wizard + console

- Provider picker (`wizard.py::_show_section` "provider" + `prompts.py` provider
  loop) gains a **`+ Add custom…`** row. Existing custom labels already appear as
  normal providers (from `available_providers()`).
- Selecting `+ Add custom…`:
  1. **Style screen** — OptionList `openai` / `anthropic`.
  2. **Connection form** — free-text inputs (label, base_url, api_key,
     extra_headers, models), modeled on the existing `advanced` section. Validate:
     non-empty label, label not colliding with a built-in provider name,
     `extra_headers` parses as JSON (blank → `{}`), `models` splits on comma.
  3. `_commit` writes the JSON entry (style/base_url/headers/models) + `.env`
     (`<LABEL>_API_KEY`, `<LABEL>_MODEL` = first model) via `persist_env`, then
     registers the provider live so it's immediately selectable and set as the
     active provider (`ZIRO_LLM_PROVIDER`).
- Console renderer stays in parity (both drive the same persist + register path).

## Error handling

- Malformed/absent `custom_providers.json` → `{}`, no crash, no providers surfaced.
- A single malformed label entry → skipped + warning; other labels load.
- Missing `<LABEL>_API_KEY` at build → same empty-key path as any provider (the
  endpoint call fails clearly).
- Label collision with a built-in → rejected at save, skipped at load.

## Testing

- `test_custom_providers_load`: JSON round-trip → `load_custom_providers` →
  `register_custom_providers` populates `_PROVIDERS`; `available_providers()`
  includes the label; malformed file → `{}`.
- `test_provider_env_helper`: built-in returns static entry, custom label derives
  `<UPPER>_API_KEY`/`<UPPER>_MODEL`.
- `test_anthropic_adapter_forwards_base_url`: `build` with a `Connection` carrying
  `base_url`/`headers` passes them to `ChatAnthropic`; `None`/empty → not passed.
- `test_openai_provider_registered`: `openai` in `available_providers()`;
  `provider_of_model("gpt-4o") == "openai"`.
- One wizard/console parity check that the custom-create path writes both the JSON
  entry and the `.env` keys.

## Out of scope

- Live capability probing for custom endpoints (static permissive caps ship).
- Per-agent `meta.yaml provider:` pointing at a custom label works for free (it's a
  normal provider name) — no extra work, no dedicated test beyond the registration test.
- SDK `create_agent` custom-provider wiring (code-first) — unchanged; a code-first
  agent already passes its own adapter/connection objects.
