# Provider ↔ Model Coupling + Thread-Sticky Selection — Design

**Status:** design (follows `2026-07-08-multi-provider-selection-anthropic-design.md`, which
shipped the native Anthropic provider + provider-first config layer).

**Problem (observed bug).** After switching the default provider to `anthropic`
via `/settings`, the session kept model `minimax/minimax-m3` (an OpenRouter id)
and sent it to Anthropic → `404 not_found_error: model: minimax/minimax-m3`.

**Root cause.** Provider and model are resolved as two *independent* axes with
nothing guaranteeing they name the same vendor. Three desync points:

1. `config.get_agent_llm` — `provider = profile.provider or get_default_provider()`
   and `model = profile.model or get_default_model(provider)` resolve separately.
   The `default` agent pins `model: minimax/minimax-m3` but **no** provider, so a
   global provider switch to `anthropic` pairs the pinned OpenRouter model with
   the Anthropic adapter.
2. `TurnRunner._build_llm` — the `/model`-override branch calls
   `get_llm(model_override, …)` with **no `provider`**, so an override always
   goes to OpenRouter regardless of the active provider.
3. `ModelPickerModal` / `_model_ids` — `/model` lists `list_models()` (the
   *default* provider's catalog only), never the *active* provider's.

Plus: nothing persists a provider/model choice per thread, so it never "stays."

## Decisions (from the user)

- **Provider-first coupling.** Provider is a first-class, explicit selection.
  `/model` is filtered to the *active* provider; switching provider lands on a
  valid model for it. Model→provider inference is the *backstop* that keeps the
  pair consistent when a stale/pinned/custom model would otherwise mismatch.
- **Thread choice overrides the agent pin.** A provider/model chosen inside a
  thread overrides that agent's pinned model *for that thread* and sticks until
  changed. The agent's pin remains the default for *fresh* threads.

## Architecture

A thread carries a coupled `(active_provider, active_model)` pair. Resolution
precedence, computed identically everywhere:

```
if an explicit MODEL choice exists (runner model_override / restored thread / --model):
    model    = that model                              # thread choice wins
    provider = explicit provider_override
             ‖ provider_of_model(model)                # model carries its provider
             ‖ profile.provider ‖ global default
else:                                                   # provider-first
    provider = explicit provider_override ‖ profile.provider ‖ global default
    model    = profile.model  IF provider_of_model(pin) ∈ {provider, unknown}
             ELSE get_default_model(provider)           # pin incompatible → provider default
```

`provider_of_model(model) -> str | None` is a cheap, offline, deterministic
heuristic (a **backstop**, not a catalog call): `"/" in id → "openrouter"`
(OpenRouter uses `vendor/slug`); `id.lower().startswith("claude") → "anthropic"`;
otherwise `None` (unknown → "don't correct", fall through to the default). It
lives in `ziro/llm/capabilities.py` (provider-neutral, torch-free) and is
extensible per provider as new native providers land.

### Components

- **`capabilities.provider_of_model(model)`** — the inference backstop. New.
- **`config.get_agent_llm`** — apply the precedence's `else` branch (provider
  authoritative; pin used only when compatible, else provider default). This
  single change fixes the 404 for *every* non-override path: TUI initial build,
  `-p` headless, `chat_once`, and subagents.
- **`TurnRunner`** — gains `provider_override` + `active_provider`; a
  `_resolve_provider_model()` implementing the full precedence (used by both
  `_build_llm` and to keep `active_provider`/`active_model` truthful);
  `_build_llm` threads the resolved `provider` into `get_llm`; new
  `switch_provider(provider, model=None)`; `switch_model` infers+carries the
  provider; `switch_agent` no longer clears a thread's explicit choice;
  `switch_thread` restores the target thread's stored pair.
- **`threads_index`** — entry gains nullable `provider`/`model`;
  `set_thread_llm(thread_id, provider, model)` + `thread_llm(thread_id)`. Written
  only on an explicit switch; read on build/resume. A thread following defaults
  stores nothing (stays `None`) and keeps tracking the defaults.
- **`ModelPickerModal` / `_model_ids`** — list `list_models(active_provider)`;
  `/model` picks stay within the active provider.
- **`/settings` provider row** — the buggy `switch_agent` rebind is replaced by
  `switch_provider(new_provider, picked_model_or_None)`, so the provider switch
  always pairs a compatible model.

### Data flow (the reported scenario, fixed)

Thread on `default` (pins `minimax/minimax-m3`), user switches provider →
`anthropic` in `/settings`:

- `/settings` persists `ZIRO_LLM_PROVIDER=anthropic` (+ optionally a picked
  `ANTHROPIC_MODEL`), then calls `switch_provider("anthropic", picked_or_None)`.
- `_resolve_provider_model()`: provider-first branch → `provider="anthropic"`;
  pin `minimax/minimax-m3` → `provider_of_model → "openrouter"` ≠ `"anthropic"`
  → `model = get_default_model("anthropic") = "claude-sonnet-5"` (or the picked
  Anthropic model).
- Builds `ChatAnthropic(model="claude-sonnet-5")`. No 404. `(anthropic,
  claude-sonnet-5)` is stored on the thread and restored on resume.

Unchanged default behavior: no provider switch → provider stays `openrouter`,
`provider_of_model("minimax/minimax-m3") == "openrouter"` → the pin is kept,
byte-identical to today.

## Error handling

- `provider_of_model` never raises; unknown → `None` → no correction (the
  explicit choice or default stands).
- `thread_llm` on a missing/legacy entry → `(None, None)` (follow defaults).
- A user-typed custom model with an unknown vendor keeps the active provider and
  is sent as-is (the provider's API owns the final validity check) — we never
  silently rewrite an explicit choice.
- Persistence failures are best-effort (atomic write; never crash a turn),
  matching the rest of `threads_index`.

## Testing

- `provider_of_model`: `vendor/slug → openrouter`, `claude-* → anthropic`,
  unknown → `None`.
- `get_agent_llm`: pinned OpenRouter model + default provider `anthropic` →
  builds `anthropic` with the Anthropic default model (not the pin); pin kept
  when compatible.
- `TurnRunner._resolve_provider_model`: the full precedence table (override
  carries provider; provider-first fresh thread; incompatible pin → provider
  default).
- `switch_provider`: sets active pair, threads provider into the built adapter
  (assert via a fake `get_llm`/adapter), persists to the thread.
- `switch_model`: infers provider from the picked model; `switch_agent` keeps an
  explicit thread choice; `switch_thread` restores a stored pair.
- `threads_index.set_thread_llm`/`thread_llm` round-trip; legacy entry →
  `(None, None)`.
- `/model` picker + `_model_ids` use the active provider (unit test the id
  source); `/settings` provider row calls `switch_provider`.

## Out of scope

- No new `/provider` command (provider is set in the wizard/`/settings`, and
  changes implicitly via a cross-provider `/model`).
- No change to `ChatSession` (rich-REPL) beyond parity needed to keep its tests
  green; the TUI + headless `TurnRunner` path is the primary target. (If
  `ChatSession` diverges, note it for a follow-up.)
- No catalog-backed provider inference (heuristic only, extensible later).
