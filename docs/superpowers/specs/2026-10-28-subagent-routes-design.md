# Subagent routes, tier config and model capabilities (F43): design

Status: approved in conversation 2026-10-27/28 (framing + phases 1-3); pending
written-spec review.
Issue: [#190](https://github.com/hRupanjan/ziro/issues/190) (F43, wave 13).
Related: F44 [#191](https://github.com/hRupanjan/ziro/issues/191) (forks inherit
the route), F51 [#195](https://github.com/hRupanjan/ziro/issues/195) (reuses the
route enumerator), F56 [#200](https://github.com/hRupanjan/ziro/issues/200)
(external children take the same route string), F57
[#196](https://github.com/hRupanjan/ziro/issues/196) (secrets per home decide
which instances are credentialed).

## 1. Goal

Let the agent that spawns a subagent choose where the child runs, as one value
`instance:tier`, without anyone pinning a provider or a model id in a file.
Give every consumer one answer to "what can this model do?". Let tier models be
set in a layered config file, with env overriding it.

### Requirements

1. **Route = `instance:tier`.** Never separate provider and model arguments
   (provider and model resolve as one pair), never a model id.
2. **Effort is separate.** An optional `effort` argument on both spawn tools.
3. **The parent picks from a menu** rendered in the tool description at graph
   build time, and the choice is re-validated at spawn.
4. **Files state needs, not models.** `*.agent.md` gets `requires:`
   (`vision`, `reasoning`, `long_context`).
5. **One capability record** per model with a per-field source.
6. **Tiers in `models.yaml`**, layered project > user home > bundled; env
   `<STEM>_<TIER>_MODEL` wins over the file.
7. **No route means exactly today's behaviour.** Existing tests pass unmodified.

### Non-goals

- The main agent's `meta.yaml` `model:` (unchanged).
- Routing to accounts in another `ZIRO_HOME` (that is F56 with `--home`).
- Cost estimation per route (F51 territory).
- Any graph topology or `AgentState` change.

## 2. Delivery

One spec, three phases, one PR each, in order. Each phase is shippable alone.

| Phase | Delivers | Main files |
|---|---|---|
| 1 | `ModelCapabilities` record + `models.yaml` loader (`capabilities`, `long_context_tokens`) | `llm/capabilities.py`, `llm/models.py`, `llm/providers/*/catalog.py`, `core/config.py` |
| 2 | `tiers:` in `models.yaml`, env override, `tier_env_var` fix | `llm/model_tiers.py`, `state/env_store.py`, `config_doctor/` |
| 3 | `route` + `effort` on spawn tools, menu, policy, `requires:` | new `subagents/routes.py`, `subagents/tool.py`, `subagents/orchestrator.py`, `subagents/models.py`, `core/agent_md.py` |

## 3. Phase 1: capability record

### 3.1 Today

`llm/capabilities.py` is a facade over each provider's `CapabilitySource`
(`list_models`, `context_length`, `max_completion_tokens`,
`supports_parameter`, `input_modalities`). Quality varies: OpenRouter reads its
live catalog; Anthropic lists ids live but answers limits from fallback tables
and claims reasoning and image input for every model; OpenAI answers from
fallback functions; custom providers mostly answer unknown.

### 3.2 The record

```python
Cap = bool | None          # None = unknown
Source = Literal["catalog", "fallback", "override", "runtime"]

@dataclass(frozen=True)
class ModelCapabilities:
    vision: Cap
    reasoning: Cap
    tools: Cap
    long_context: Cap
    context_length: int | None
    max_output: int | None
    sources: Mapping[str, Source]   # field name -> where the value came from

def model_capabilities(model: str, provider: str | None = None,
                       thread: str | None = None) -> ModelCapabilities
```

### 3.3 Derivation (one place)

| Field | Rule |
|---|---|
| `vision` | `"image"` in `input_modalities` |
| `reasoning` | `supports_parameter("reasoning")` |
| `tools` | `supports_parameter("tools")` |
| `long_context` | `context_length >= long_context_tokens` (default 200000); unknown length -> `None` |
| `context_length`, `max_output` | the existing facade calls |

Each `CapabilitySource` gains one attribute, `answers_from: Literal["catalog",
"fallback"]`, default `"fallback"`. OpenRouter sets `"catalog"`. That labels the
non-overridden fields.

### 3.4 Overrides

`models.yaml` `capabilities.<provider>.<model>: {field: value}` wins over
everything and is labelled `override`. Phase 1 adds the loader in
`core/config.py` reading `models.yaml` across `resolve_config_layers()`, merged
per key with the most specific layer winning. Phase 1 reads only
`capabilities` and `long_context_tokens`; phase 2 adds `tiers`.

An untrusted project layer (the doctor's existing `risky` notion) may set
capability overrides only to `False`: it can narrow what a model is trusted to
do, never widen it.

### 3.5 Runtime learning

A media rejection already recorded per thread (`mark_rejected`) sets `vision`
to `False` for that thread, labelled `runtime`. Effort rejections
(`effort_rejected`) do not change `reasoning`; they are per effort level and
stay where they are.

### 3.6 Rules

- Unknown never satisfies a requirement; menus show it as `?`.
- Computed on demand; the catalogs underneath are already cached, so the
  record has no cache of its own to go stale.
- `tools: False` disqualifies a model as a route (phase 3).

### 3.7 Consumers in phase 1

`/model` info shows the record with sources. `io/media_filter.py` keeps
calling `input_modalities` directly (same data, no behaviour change).

## 4. Phase 2: tier config

### 4.1 Today

A tier resolves only from env `<PROVIDER>_<TIER>_MODEL`, falling back to
`get_default_model(provider)`. `tier_env_var` uses `provider.upper()`, so a
custom label `openrouter-team` yields the unsettable
`OPENROUTER-TEAM_PLANNING_MODEL`.

### 4.2 File shape

```yaml
long_context_tokens: 200000
tiers:
  openrouter:
    planning: anthropic/claude-opus-5-5
    execution: anthropic/claude-sonnet-5-5
    fast_execution: anthropic/claude-haiku-5-5
  openrouter-team:            # custom provider label, keyed as-is
    execution: openai/gpt-6
capabilities:
  openrouter:
    some/model: {vision: false}
```

Layers merge per `provider.tier`; a project can pin one tier and inherit the
rest. Bundled defaults ship no tier pins.

Other top-level keys in the same file are owned by other specs and read by
the same loader: `cache: {enabled, ttl, routing_hints}` (#208 and F54). The
loader ignores unknown top-level keys with a doctor warning, so those specs
can land in any order.

### 4.3 Resolution in `resolve_tier_model(tier, provider)`

1. env `<STEM>_<TIER>_MODEL`, `STEM = _env_stem(provider)`;
2. `models.yaml` `tiers.<provider>.<tier>`, most specific layer;
3. `get_default_model(provider)` (today's fallback).

All callers already go through this function (`resolve_model_token`, the
orchestrator's execution fallback, `hooks/cc.py` fast-tier adapter, the
wizard), so none change.

### 4.4 `tier_env_var` fix

Switch to `_env_stem()`: `openrouter-team` -> `OPENROUTER_TEAM_PLANNING_MODEL`.
Built-in names are byte-identical, so existing `.env` files keep working. The
wizard calls `tier_env_var` and inherits the fix.

### 4.5 Untrusted project layer

An untrusted project `models.yaml` may map a tier only to a model the
provider's `list_models` returns. Otherwise the entry is ignored with a doctor
warning. A cloned repo cannot point a tier at an arbitrary id. If the provider
cannot list models, untrusted tier pins are ignored.

### 4.6 Validation and visibility

- `config_doctor/discover.py` registers `models.yaml` per layer as a new
  `models` kind (one `add(...)` line, same `risky` flag).
- Unknown tier name or unconfigured provider label: doctor warning, entry
  ignored.
- Tier pin whose model has `tools: False`: doctor warning (enforced at route
  time).
- Malformed file: doctor error; the loader falls back to env + defaults and
  never crashes a turn.
- `/model` info lists each tier's resolved model and source (`env`,
  `config:<layer>`, `default`).

## 5. Phase 3: routes

### 5.1 Tool signature

```python
spawn_subagent(agent_id, task, background=False, route=None, effort=None)
dispatch_subagents(tasks=[{agent_id, task, route?, effort?}])
```

- `route`: `instance:tier` (`anthropic:planning`,
  `openrouter-team:fast_execution`). A bare `tier` means that tier on the
  parent's provider. An **instance** is a configured provider label in the
  current home: a built-in provider whose credential is set, or a custom
  provider from `llm/custom.py`.
- `effort`: one of `VALID_REASONING_EFFORTS`.
- A third segment, or a model id where a tier belongs, is refused.

### 5.2 Menu (`subagents/routes.py`)

```python
@dataclass(frozen=True)
class Route:
    instance: str
    tier: str
    model: str
    caps: ModelCapabilities

def enumerate_routes(policy: SpawnPolicy) -> list[Route]
def validate_route(raw: str | None, effort: str | None, *, requires, policy,
                   parent_provider) -> Route | Refusal
```

`enumerate_routes` takes credentialed instances × `MODEL_TIERS`, drops what
policy disallows and models with `tools: False`, resolves each through
`resolve_tier_model` and `model_capabilities`. `_enumerate_children` appends:

```
Routes (route="instance:tier"):
  anthropic:planning -> claude-opus-5-5 · 200k · reasoning ✓ vision ✓
  openrouter:fast_execution -> anthropic/claude-haiku-5-5 · 200k · reasoning ✓ vision ✓
  openrouter-team:execution -> openai/gpt-6 · ? · reasoning ? vision ?
```

Each child line in the menu lists its `requires:`. The menu is capped at 24
routes, grouped by instance; past the cap it prints `+N more` per instance.

### 5.3 Validation at spawn

Re-checked at spawn, since credentials and catalogs can change mid-session. In
order:

1. The route parses and the tier is in `MODEL_TIERS`.
2. The instance is credentialed now.
3. Policy allows it (`routing.enabled`, `allowed_providers`, `allowed_tiers`).
4. The resolved model satisfies the child's `requires:` and has `tools` not
   `False` (unknown fails `requires:` but not the tools check, so custom
   providers stay usable).
5. `effort` is valid and the model's `reasoning` is not `False`.

Any failure returns a refusal `ToolMessage` naming the failed check and listing
the legal routes for that child. A route is never rewritten silently.

### 5.4 Policy

Provider-neutral block in `subagent_policy.yaml` (`SpawnPolicy.routing`):

```yaml
routing:
  enabled: true            # false -> any route is refused; effort still accepted
  allowed_providers: []    # empty = every credentialed instance
  allowed_tiers: []        # empty = every tier
```

### 5.5 Resolution

`resolve_subagent_run_config` returns `(provider, candidates, effort)`:

- **Provider:** the route's instance, else the parent's provider (replaces
  `active_provider` in `run_subagent`).
- **Tier:** route tier > file `model:` tier token > `model_defaults` tier for
  that provider > `execution`.
- **Effort:** `effort` argument > file `reasoning_effort` > `model_defaults` >
  env default inside `get_llm`.

Candidate failover stays inside the chosen provider. `get_child_graph` already
keys its cache on `(provider, model, reasoning_effort, ...)`; no change.

### 5.6 `requires:`

Optional list in `*.agent.md` frontmatter, values from `vision`, `reasoning`,
`long_context`, read off `AgentDefinition.frontmatter` where the profile is
built. Unknown values are a doctor error and the entry is ignored. A child's
default route (no `route` passed) is checked too: a mismatch fails at spawn
with the same refusal.

### 5.7 Back-compat

- No `route` and no `effort`: today's behaviour, byte for byte.
- A literal model id in `*.agent.md` `model:` or `model_defaults` still runs,
  with a deprecation warning once per session and a doctor issue pointing at
  `models.yaml` tiers.
- Per-provider `model_defaults` keys stay readable, documented as deprecated.

### 5.8 Security

- Enumeration reads only the current home; a route cannot reach another
  home's account.
- Routing changes the model only, never tools or permissions. The existing
  rule stands: a HITL-gated parent cannot allow a shell- or write-capable
  child, whatever the route.
- The parent LLM controls `route` and `effort`; both are validated against an
  enumerated allowlist, never interpolated into env names or paths.

### 5.9 Visibility

Spawn trace, TUI subagent line and Langfuse metadata carry `route`, `effort`,
resolved model, and `chosen_by: parent | default`.

### 5.10 Coordination

- F44: a forked child inherits the parent's route unless the fork passes one.
- F51: reuses `enumerate_routes` and `validate_route`.
- F56: an external-harness child takes the same `route` string.

## 6. Error handling summary

| Situation | Behaviour |
|---|---|
| `models.yaml` malformed | doctor error; env + defaults used; turn proceeds |
| Override or tier for unknown provider/tier | doctor warning; entry ignored |
| Untrusted layer widens a capability or pins an unlisted model | entry ignored; doctor warning |
| Catalog fetch fails | fields fall back to `None`/fallback; routes show `?` |
| Bad route / effort from the parent | refusal `ToolMessage` with the legal list |
| Credential removed mid-session | route refused at spawn (fail closed) |
| Child's default model fails `requires:` | refused at spawn with the legal list |
| Literal model id in a file | runs; warning + doctor issue |

## 7. Testing

**Phase 1**
- Every built-in provider returns the full record shape with per-field sources.
- An override flips a field and is labelled `override`; an untrusted layer can
  only set `False`.
- A recorded media rejection sets `vision` False for that thread only.
- `long_context_tokens` threshold honoured; unknown length gives `None`.
- A custom provider with no data returns all-unknown.

**Phase 2**
- Env beats config, config beats default.
- Project layer overrides one `provider.tier`, inherits the rest.
- Custom label resolves through `_env_stem`; built-in env var names unchanged.
- Untrusted project tier pin to an unlisted model is ignored.
- Malformed file falls back cleanly and the doctor reports it.

**Phase 3**
- Existing subagent suite passes unmodified (no-route regression).
- `anthropic:planning` from an OpenRouter parent runs Anthropic's planning
  model; two children on two providers run concurrently; `openrouter` and
  `openrouter-team` children run concurrently on separate accounts.
- Each of the five validation failures returns its refusal with the legal list.
- `requires: [vision]` hides non-vision routes and refuses an explicit one.
- `effort` on a `reasoning: False` model is refused.
- `routing.enabled: false` refuses any route.
- Menu cap and grouping render.
- Credentials removed mid-session fail closed.
- Literal model id in a file warns and shows in the doctor.

Every phase: `uv run pytest` and `uv run mypy .` clean.
