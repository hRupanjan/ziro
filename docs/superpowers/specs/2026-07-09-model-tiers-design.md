# Model Tiers: PLANNING / EXECUTION / FAST_EXECUTION per-provider defaults

**Date:** 2026-07-09
**Status:** Approved (brainstorming), pending implementation plan

## Problem

Subagents currently pick their model from `<PROVIDER>_SUBAGENT_MODELS` — a flat,
comma-separated env var shared by every subagent under a given provider,
originally an ordered failover list but with no way to differentiate model
choice *by subagent role* (a cheap reflection worker and a heavier research
scout get the same candidates). There's also no way to express "use whichever
model this provider designates for planning-grade work" from a config file —
only a literal model id or nothing.

We want:
1. Three logical model **tiers** — `planning`, `execution`, `fast_execution` —
   each with its own default model **per provider**.
2. A `${TIER_MODEL}` token (e.g. `${EXECUTION_MODEL}`) usable in any
   config's `model:` field — main agent `meta.yaml`, subagent `*.agent.md`,
   code-first `AgentSpec.llm` — resolved against whichever provider is active
   at build time.
3. Per-subagent-type, per-provider **defaults** (model list + reasoning
   effort) declared in `subagent_policy.yaml`, so a project/parent agent can
   tune a subagent's model without editing the subagent's own file.
4. Wizard/Settings UI to set the tier env vars, pre-filled from existing env,
   picking from the live provider catalog otherwise.
5. The whole thing must generalize to new providers and new tiers without
   per-name code changes — `${PROVIDER}_${TIER}_MODEL` is a *derivation*, not
   an enumeration.

## Current state (verified in code)

- `ziro/state/env_store.py`: `PROVIDER_ENV = {provider: {"key": ..., "model": ...}}`
  is the single source of truth for provider→env-var-name mapping.
  `USER_ENV_KEYS` is the static tuple of vars the wizard is allowed to write.
- `ziro/core/config.py`: `get_default_model(provider)` reads
  `PROVIDER_ENV[prov]["model"]` env, falls to a hardcoded
  `PROVIDER_DEFAULT_MODEL` dict. `compatible_model(pinned, provider)` is the
  single chokepoint both `get_agent_llm` and the TUI runner use to decide
  pinned-vs-default. `subagent_models(provider)` reads
  `<PROVIDER>_SUBAGENT_MODELS` (CSV), falls to `[get_default_model(provider)]`.
- `ziro/subagents/orchestrator.py::run_subagent` calls `subagent_models(active_provider)`
  for its candidate list (line ~281) and walks it with error-triggered failover
  (try next candidate only on a transient exec error, never on success — not a
  random pick). `get_child_graph` reads `profile.reasoning_effort` directly
  (no per-call override today).
- `ziro/subagents/models.py::SpawnPolicy` (`subagent_policy.yaml`) has no
  model-related fields yet.
- `*.agent.md` frontmatter already supports `model:` and `reasoning_effort:`
  keys generically (`agent_md.py::parse_agent_md` is schema-free YAML), but no
  shipped subagent sets them — both are `None` today, comment-documented as
  "inherited" from the `SUBAGENT_MODELS` list.
- `ziro/spec.py::AgentSpec.llm: Union[LLMAdapter, str, None]` — a string flows
  through the normal env/provider path, i.e. through `compatible_model`.
- An existing `${VAR}` interpolator exists (`config.py::load_mcp_config`,
  ~line 139) for MCP server config — path tokens + `os.path.expandvars` +
  warn-on-unresolved. Precedent for `${}` syntax in this codebase, but it's
  substring-interpolating and env-only; the tier resolver below is a
  **separate, simpler, whole-value-only** mechanism because it needs
  active-provider context that plain env expansion doesn't have.
- `USER_ENV_KEYS` does **not** include `*_SUBAGENT_MODELS` today — it was never
  wizard-writable, so retiring it touches no onboarding UI.

## Design

### 1. Tiers are derived, not enumerated

`ziro/state/env_store.py`:

```python
MODEL_TIERS: tuple[str, ...] = ("planning", "execution", "fast_execution")
# Add a tier by appending here — nothing else names tiers by string literal.

def tier_env_var(provider: str, tier: str) -> str:
    """${PROVIDER}_${TIER}_MODEL, e.g. OPENROUTER_PLANNING_MODEL."""
    return f"{provider.upper()}_{tier.upper()}_MODEL"
```

`PROVIDER_ENV` is unchanged (`key`/`model` only) — a new provider only needs
its existing registration; tier vars fall out of `tier_env_var` for free.

`USER_ENV_KEYS` (the constant) is removed and replaced by a function,
`writable_env_keys() -> tuple[str, ...]`, returning the existing static base
tuple plus `tier_env_var(p, t) for p in PROVIDER_ENV for t in MODEL_TIERS`
(computed at call time, not hand-listed). Every call site that currently
references the `USER_ENV_KEYS` constant is updated to call the function
instead.

### 2. Token resolution — new `ziro/llm/model_tiers.py`

```python
from ziro.state.env_store import MODEL_TIERS, tier_env_var

TIER_TOKENS: dict[str, str] = {
    f"${{{tier.upper()}_MODEL}}": tier for tier in MODEL_TIERS
}
# {"${PLANNING_MODEL}": "planning", "${EXECUTION_MODEL}": "execution",
#  "${FAST_EXECUTION_MODEL}": "fast_execution"}

def resolve_tier_model(tier: str, provider: str) -> str:
    """<PROVIDER>_<TIER>_MODEL env; unset -> collapses to <PROVIDER>_MODEL
    (config.get_default_model), never raises."""
    import os
    from ziro.core.config import get_default_model
    return os.getenv(tier_env_var(provider, tier)) or get_default_model(provider)

def resolve_model_token(value: str | None, provider: str) -> str | None:
    """Whole-string token match only (not substring interpolation like the
    MCP resolver) — a model id can't be "foo-${EXECUTION_MODEL}-bar". None or
    a literal model id passes through unchanged."""
    tier = TIER_TOKENS.get(value) if value else None
    return resolve_tier_model(tier, provider) if tier else value
```

### 3. Consumption — one shared resolver, several call sites

- `config.compatible_model(pinned, provider)` (config.py ~88): resolve
  `pinned` through `resolve_model_token` first; the existing
  provider-match logic then runs on the resolved (already concrete) id. This
  is the single chokepoint for **both** the main agent's `meta.yaml model:`
  field and any code-first `AgentSpec.llm` string (both already flow through
  `compatible_model` via `get_agent_llm`) — no separate wiring needed for
  either.
- `get_summary_llm` / `get_reflection_llm` (config.py ~450/506): wrap
  `cfg.summary_model or model` / `cfg.reflect_model or model` through
  `resolve_model_token(..., provider)` before the final `OPENROUTER_MODEL`
  literal fallback.

### 4. Subagent policy — `SpawnPolicy` + `subagent_policy.yaml`

`ziro/subagents/models.py`:

```python
class SubagentModelDefault(BaseModel):
    model: list[str] = Field(default_factory=list)   # tokens and/or literal ids
    reasoning_effort: str | None = None

class SpawnPolicy(BaseModel):
    ...
    model_defaults: dict[str, dict[str, SubagentModelDefault]] = Field(default_factory=dict)
    # { subagent_id | "default": { provider: SubagentModelDefault } }
```

`subagent_policy.yaml` example:

```yaml
model_defaults:
  scout:
    openrouter: { model: ["${EXECUTION_MODEL}", "${FAST_EXECUTION_MODEL}"], reasoning_effort: medium }
    anthropic:  { model: ["${EXECUTION_MODEL}"], reasoning_effort: medium }
  reflector:
    openrouter: { model: ["${FAST_EXECUTION_MODEL}"], reasoning_effort: low }
  default:                                    # any subagent id not listed above
    openrouter: { model: ["${EXECUTION_MODEL}"] }
```

New `orchestrator.resolve_subagent_run_config(agent_id, provider, profile, policy) -> tuple[list[str], str | None]`:

Precedence, independently for model and reasoning_effort:
1. The subagent's own `.agent.md` frontmatter field, if set (model → wrapped
   as a 1-item list).
2. `policy.model_defaults[agent_id][provider]`.
3. `policy.model_defaults["default"][provider]`.
4. Tier fallback: `[resolve_tier_model("execution", provider)]` for model,
   `None` (→ `OPENROUTER_REASONING_EFFORT` env default inside `get_llm`) for
   reasoning_effort.

Every model string collected from any of these steps passes through
`resolve_model_token(m, provider)` before use.

This replaces the `subagent_models(active_provider)` call in
`run_subagent` (orchestrator.py ~277-281). The **existing** error-triggered
failover loop (line ~287: try next candidate only when the previous attempt
raised a transient exec error, `GraphRecursionError`/`GraphBubbleUp` excepted)
is unchanged — only where the candidate list comes from changes.

`get_child_graph` (orchestrator.py ~129) gains a `reasoning_effort: str | None`
parameter, threaded into its internal `get_llm(...)` call (~153) instead of
reading `profile.reasoning_effort` directly, and added to the graph-cache key
(currently `(agent_id, fingerprint, provider, model)`) — otherwise two
subagent runs with the same model but different resolved effort collide in
the cache and silently reuse the wrong binding.

### 5. Retirement

`config.subagent_models()` and reading `<PROVIDER>_SUBAGENT_MODELS` are
deleted. Confirmed not part of `USER_ENV_KEYS`/wizard — no onboarding UI
changes from this removal. `scout.agent.md` / `reflector.agent.md` header
comments (`"model: inherited — subagents run on the active provider's
<PROVIDER>_SUBAGENT_MODELS list"`) are rewritten to describe the new
precedence chain, and both are given an explicit tier pin appropriate to
their role (scout → `${EXECUTION_MODEL}`, reflector → `${FAST_EXECUTION_MODEL}`)
as a demonstration/default rather than left blank.

### 6. Wizard / Settings / Console UI

`app/tui/screens/wizard.py`: the existing `"model"` section (~156-169,
202-213, 292-299/329-334) is hardcoded to `PROVIDER_ENV[provider]["model"]`.
Its Input+OptionList filter-picker build is refactored into a small helper
parametrized by `(field_key, label, env_var, prefill)`. `MODEL_TIERS` drives a
loop that builds one new **optional, individually skippable** advanced
section per tier — section id = tier name, label = `tier.replace("_", " ").title() + " Model"`,
target env var = `tier_env_var(active_provider, tier)`. Prefill = current env
value if set; else blank with a hint line showing the resolved fallback
(`"blank = use <current <PROVIDER>_MODEL value>"`). Esc skips a tier (leaves
it unset). A newly-appended `MODEL_TIERS` entry gets a wizard step
automatically — no per-tier wizard code to add.

`SettingsScreen`: `_SETTINGS_ROWS` gains one row per tier (same loop over
`MODEL_TIERS`), each re-pushing `WizardScreen(sections=(tier,))` — identical
pattern to the existing "model"/"provider" rows. Switching the active
provider inside Settings and reopening a tier row naturally re-prefills from
that provider's own env value, since prefill re-keys off `self._provider` per
screen instance — this satisfies "prefill shows the right box per provider on
switch" without extra state.

`app/onboarding/prompts.py` console path: `_wizard_console` gains one
free-text prompt per tier (same loop over `MODEL_TIERS`), mirroring the
existing model prompt (hint shows a catalog example, blank = skip/unset).

`subagent_policy.yaml`'s `model_defaults` is **not** wizard-exposed — it's a
project/agent-file concern (per-subagent-type tuning), not a global user
setting.

## Out of scope

- No hardcoded per-tier-per-provider bootstrap default dict — an unset tier
  collapses to `<PROVIDER>_MODEL`, so until a user sets the new env vars, all
  3 tiers behave exactly as today (single default).
- `${TIER}` tokens are whole-value matches only, not substring interpolation
  — consistent with "a model id is atomic," but distinct from the MCP
  `${VAR}` resolver's substring behavior; not unifying the two mechanisms.
- No tier-level failover *within* a single env var (e.g. no comma list inside
  `OPENROUTER_EXECUTION_MODEL` itself) — ordered failover only exists via
  `subagent_policy.yaml`'s `model:` list field.

## Testing

- Unit: `resolve_tier_model`/`resolve_model_token` — set/unset env var, known
  token, unknown token, literal passthrough, unknown provider.
- Unit: `compatible_model` with a tier-token pinned model — resolves then
  applies existing provider-match logic correctly.
- Unit: `resolve_subagent_run_config` precedence chain — all 4 levels, both
  model and reasoning_effort resolved independently.
- Integration: `run_subagent` failover still walks a multi-item
  `model_defaults` list on a simulated transient error.
- Regression: existing subagent/config tests referencing
  `subagent_models`/`SUBAGENT_MODELS` updated or removed.
- Wizard: a TUI snapshot test (if one exists for the wizard) covering a new
  tier section render; manual verification of prefill-on-provider-switch.

## Migration / back-compat

- `<PROVIDER>_MODEL` and everything reading it: unchanged.
- `<PROVIDER>_SUBAGENT_MODELS`: removed, no back-compat shim (never
  wizard-exposed, low blast radius) — any user relying on it needs to move to
  `subagent_policy.yaml`'s `model_defaults`. Called out in the plan's PR
  description.
- `AgentSpec.llm` as a tier-token string works automatically via
  `compatible_model` — no `ziro/spec.py` changes needed.
