# Model Tiers (PLANNING / EXECUTION / FAST_EXECUTION) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add three role-based model tiers (`planning`, `execution`, `fast_execution`), one default per provider, resolvable via a `${TIER_MODEL}` token in any model-config field (main agent, subagent, code-first `AgentSpec`), plus a structured per-subagent-type/provider model+reasoning-effort policy table that replaces the old CSV failover list — all pattern-derived so a new provider or tier needs no per-name code.

**Architecture:** A tiny pure resolver module (`ziro/llm/model_tiers.py`) turns a `${TIER_MODEL}` token into a concrete model id for the active provider, falling back to that provider's existing single default. This resolver is threaded into the one existing chokepoint the main agent already uses (`config.compatible_model`) and into a new orchestrator-side resolver (`resolve_subagent_run_config`) that reads an extended `SpawnPolicy.model_defaults` table instead of the retired `<PROVIDER>_SUBAGENT_MODELS` CSV env var. The existing error-triggered failover loop in `run_subagent` is unchanged — only where its candidate list comes from changes.

**Tech Stack:** Python 3.11, Pydantic v2, pytest (`pytest-asyncio` for async tests), Textual 8.2.7 (wizard/settings screens).

## Global Constraints

- Env var names are ALWAYS derived as `f"{provider.upper()}_{tier.upper()}_MODEL"` (`env_store.tier_env_var`) — never hand-listed per provider or per tier anywhere else in the codebase.
- Adding a tier = append one string to `env_store.MODEL_TIERS`. Adding a provider = the existing `PROVIDER_ENV` registration only. Neither requires touching `model_tiers.py`, the wizard, or the orchestrator.
- `${TIER_MODEL}` tokens are **whole-value matches only** (not substring interpolation like the existing MCP `${VAR}` resolver) — a model id can't embed a token mid-string.
- An unset tier env var collapses to `<PROVIDER>_MODEL` (`config.get_default_model`) — no new hardcoded per-tier-per-provider bootstrap dict.
- `PROVIDER_ENV` (`ziro/state/env_store.py`) keeps its existing shape (`{"key": ..., "model": ...}` only) — verified by `tests/test_env_store_providers.py::test_provider_env_mapping`, which must keep passing unmodified.
- `config.subagent_models()` and reading `<PROVIDER>_SUBAGENT_MODELS` are deleted (not deprecated) — confirmed zero other call sites before deletion.
- Existing tests listed per-task below must keep passing; where a test hardcodes now-changed behavior, the task updates it in place (shown in full).

---

### Task 1: Model tiers are derived, not enumerated (`env_store.py`)

**Files:**
- Modify: `packages/ziro-core/src/ziro/state/env_store.py:19-40`
- Test: `tests/test_env_store_providers.py`

**Interfaces:**
- Produces: `MODEL_TIERS: tuple[str, ...]` (module-level constant, `("planning", "execution", "fast_execution")`), `tier_env_var(provider: str, tier: str) -> str`, `USER_ENV_KEYS: tuple[str, ...]` (extended, still a plain tuple).
- Consumes: nothing new (uses the existing `PROVIDER_ENV` dict, unchanged).

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_env_store_providers.py`:

```python
def test_tier_env_var_is_derived():
    from ziro.state.env_store import tier_env_var

    assert tier_env_var("openrouter", "planning") == "OPENROUTER_PLANNING_MODEL"
    assert tier_env_var("openrouter", "execution") == "OPENROUTER_EXECUTION_MODEL"
    assert tier_env_var("anthropic", "fast_execution") == "ANTHROPIC_FAST_EXECUTION_MODEL"


def test_model_tiers_constant():
    from ziro.state.env_store import MODEL_TIERS

    assert MODEL_TIERS == ("planning", "execution", "fast_execution")


def test_user_env_keys_includes_generated_tier_vars():
    from ziro.state.env_store import USER_ENV_KEYS

    assert "OPENROUTER_PLANNING_MODEL" in USER_ENV_KEYS
    assert "OPENROUTER_EXECUTION_MODEL" in USER_ENV_KEYS
    assert "OPENROUTER_FAST_EXECUTION_MODEL" in USER_ENV_KEYS
    assert "ANTHROPIC_PLANNING_MODEL" in USER_ENV_KEYS
    assert "ANTHROPIC_EXECUTION_MODEL" in USER_ENV_KEYS
    assert "ANTHROPIC_FAST_EXECUTION_MODEL" in USER_ENV_KEYS
    # base keys still present, unchanged
    assert "OPENROUTER_MODEL" in USER_ENV_KEYS
    assert "DATABASE_URL" in USER_ENV_KEYS


def test_provider_env_mapping_unchanged():
    """PROVIDER_ENV keeps its original 2-key shape — tier vars are DERIVED via
    tier_env_var(), never added as extra keys here."""
    from ziro.state.env_store import PROVIDER_ENV

    assert PROVIDER_ENV["openrouter"] == {"key": "OPENROUTER_API_KEY", "model": "OPENROUTER_MODEL"}
    assert PROVIDER_ENV["anthropic"] == {"key": "ANTHROPIC_API_KEY", "model": "ANTHROPIC_MODEL"}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_env_store_providers.py -v`
Expected: the 3 new tests FAIL with `ImportError: cannot import name 'tier_env_var'` / `AttributeError` (no `MODEL_TIERS`); `test_provider_env_mapping_unchanged` PASSES already (it duplicates the existing `test_provider_env_mapping`, kept as a regression pin).

- [ ] **Step 3: Implement**

Replace `packages/ziro-core/src/ziro/state/env_store.py:19-40` (from the `USER_ENV_KEYS` comment through the closing `}` of `PROVIDER_ENV`) with:

```python
# The global default-provider selector, and each provider's key/model env names.
# This is the config-free single source of truth the wizard AND config read.
DEFAULT_PROVIDER_ENV = "ZIRO_LLM_PROVIDER"
PROVIDER_ENV: dict[str, dict[str, str]] = {
    "openrouter": {"key": "OPENROUTER_API_KEY", "model": "OPENROUTER_MODEL"},
    "anthropic": {"key": "ANTHROPIC_API_KEY", "model": "ANTHROPIC_MODEL"},
}

# Model tiers: role-based per-provider defaults. Append here to add a tier —
# the env var name (tier_env_var) and every consumer (token map, wizard
# sections) derive from this list; nothing else names a tier by string
# literal.
MODEL_TIERS: tuple[str, ...] = ("planning", "execution", "fast_execution")


def tier_env_var(provider: str, tier: str) -> str:
    """The env var a model tier reads, e.g. tier_env_var("openrouter", "planning")
    -> "OPENROUTER_PLANNING_MODEL". Pattern-derived so a new provider (already
    requires a PROVIDER_ENV entry) or a new MODEL_TIERS entry needs no other
    code change."""
    return f"{provider.upper()}_{tier.upper()}_MODEL"


# The keys the wizard / settings screen may write. Anything else in the file
# is preserved verbatim on merge but never authored by us.
USER_ENV_KEYS: tuple[str, ...] = (
    "ZIRO_LLM_PROVIDER",
    "ZIRO_REASONING_EFFORT",
    "OPENROUTER_API_KEY",
    "OPENROUTER_MODEL",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_MODEL",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_HOST",
    "DATABASE_URL",
) + tuple(
    tier_env_var(provider, tier)
    for provider in PROVIDER_ENV
    for tier in MODEL_TIERS
)
```

Note: `PROVIDER_ENV` moves ABOVE `MODEL_TIERS`/`tier_env_var`/`USER_ENV_KEYS` (it was already first in the file relative to `USER_ENV_KEYS` — just keep it that way; only the comment ordering/new block are new).

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_env_store_providers.py -v`
Expected: PASS (all tests, old and new).

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/state/env_store.py tests/test_env_store_providers.py
git commit -m "feat(env_store): derive per-provider model-tier env var names"
```

---

### Task 2: Token resolution (`ziro/llm/model_tiers.py`)

**Files:**
- Create: `packages/ziro-core/src/ziro/llm/model_tiers.py`
- Test: `tests/test_model_tiers.py`

**Interfaces:**
- Consumes: `ziro.state.env_store.MODEL_TIERS`, `tier_env_var` (Task 1); `ziro.core.config.get_default_model` (existing, lazily imported to avoid a circular import — `config.py` will import THIS module in Task 3).
- Produces: `TIER_TOKENS: dict[str, str]` (e.g. `{"${PLANNING_MODEL}": "planning", ...}`), `resolve_tier_model(tier: str, provider: str) -> str`, `resolve_model_token(value: str | None, provider: str) -> str | None`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_model_tiers.py`:

```python
"""Model-tier token resolution: ${TIER_MODEL} -> a concrete model id."""

from __future__ import annotations


def test_tier_tokens_generated_from_model_tiers():
    from ziro.llm.model_tiers import TIER_TOKENS

    assert TIER_TOKENS == {
        "${PLANNING_MODEL}": "planning",
        "${EXECUTION_MODEL}": "execution",
        "${FAST_EXECUTION_MODEL}": "fast_execution",
    }


def test_resolve_tier_model_reads_env(monkeypatch):
    from ziro.llm.model_tiers import resolve_tier_model

    monkeypatch.setenv("OPENROUTER_PLANNING_MODEL", "big/reasoner")
    assert resolve_tier_model("planning", "openrouter") == "big/reasoner"


def test_resolve_tier_model_collapses_to_provider_default(monkeypatch):
    from ziro.llm.model_tiers import resolve_tier_model

    monkeypatch.delenv("OPENROUTER_EXECUTION_MODEL", raising=False)
    monkeypatch.setenv("OPENROUTER_MODEL", "std/model")
    assert resolve_tier_model("execution", "openrouter") == "std/model"


def test_resolve_model_token_matches_whole_value_only(monkeypatch):
    from ziro.llm.model_tiers import resolve_model_token

    monkeypatch.setenv("OPENROUTER_FAST_EXECUTION_MODEL", "cheap/model")
    assert resolve_model_token("${FAST_EXECUTION_MODEL}", "openrouter") == "cheap/model"
    # a literal id is passed through unchanged, even one that CONTAINS token text
    assert resolve_model_token("vendor/foo-${FAST_EXECUTION_MODEL}-bar", "openrouter") == \
        "vendor/foo-${FAST_EXECUTION_MODEL}-bar"
    assert resolve_model_token("literal/id", "openrouter") == "literal/id"
    assert resolve_model_token(None, "openrouter") is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_model_tiers.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ziro.llm.model_tiers'`.

- [ ] **Step 3: Implement**

Create `packages/ziro-core/src/ziro/llm/model_tiers.py`:

```python
"""Model tiers: role-based per-provider default models (PLANNING/EXECUTION/
FAST_EXECUTION). A ``${TIER_MODEL}`` token is a whole-value match resolved
against whichever provider is active at build time — usable in a main
agent's ``meta.yaml`` ``model:`` field, a subagent's ``*.agent.md`` ``model:``
field, or ``subagent_policy.yaml``'s ``model_defaults``.
"""
from __future__ import annotations

import os

from ziro.state.env_store import MODEL_TIERS, tier_env_var

TIER_TOKENS: dict[str, str] = {
    f"${{{tier.upper()}_MODEL}}": tier for tier in MODEL_TIERS
}


def resolve_tier_model(tier: str, provider: str) -> str:
    """``<PROVIDER>_<TIER>_MODEL`` env; unset -> collapses to ``<PROVIDER>_MODEL``
    (``config.get_default_model``), never raises."""
    from ziro.core.config import get_default_model

    return os.getenv(tier_env_var(provider, tier)) or get_default_model(provider)


def resolve_model_token(value: str | None, provider: str) -> str | None:
    """Whole-string token match only — ``"${EXECUTION_MODEL}"`` resolves, but a
    model id can't embed a token mid-string (unlike the MCP ``${VAR}``
    resolver). ``None`` or a literal model id passes through unchanged."""
    tier = TIER_TOKENS.get(value) if value else None
    return resolve_tier_model(tier, provider) if tier else value
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_model_tiers.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/model_tiers.py tests/test_model_tiers.py
git commit -m "feat(llm): add \${TIER_MODEL} token resolver"
```

---

### Task 3: Wire `compatible_model` — main agent + `AgentSpec.llm` get tier tokens for free

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/config.py:88-98`
- Test: `tests/test_provider_model_coupling.py`

**Interfaces:**
- Consumes: `ziro.llm.model_tiers.resolve_model_token` (Task 2).
- Produces: `compatible_model(pinned: str | None, provider: str) -> str` (signature unchanged, now tier-token-aware).

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_provider_model_coupling.py`:

```python
def test_compatible_model_resolves_tier_token(monkeypatch):
    import ziro.core.config as config

    monkeypatch.setenv("OPENROUTER_EXECUTION_MODEL", "openrouter/exec-model")
    monkeypatch.setenv("ANTHROPIC_EXECUTION_MODEL", "claude-exec-model")
    assert config.compatible_model("${EXECUTION_MODEL}", "openrouter") == "openrouter/exec-model"
    assert config.compatible_model("${EXECUTION_MODEL}", "anthropic") == "claude-exec-model"


def test_compatible_model_tier_token_unset_collapses_to_provider_default(monkeypatch):
    import ziro.core.config as config

    monkeypatch.delenv("ANTHROPIC_PLANNING_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    assert config.compatible_model("${PLANNING_MODEL}", "anthropic") == "claude-sonnet-5"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_provider_model_coupling.py -v`
Expected: the 2 new tests FAIL (`compatible_model` currently treats `"${EXECUTION_MODEL}"` as an opaque unknown-vendor literal and returns it unchanged instead of resolving it).

- [ ] **Step 3: Implement**

Replace `packages/ziro-core/src/ziro/core/config.py:88-98`:

```python
def compatible_model(pinned: str | None, provider: str) -> str:
    """The model to use for ``provider``: the pinned model when it belongs to
    ``provider`` (or an unknown vendor), else the provider's default. The single
    "pin-vs-provider-default" decision shared by ``get_agent_llm`` and the runner
    — keeps provider+model from desyncing when an agent pins a model for a
    different provider than the active one."""
    from ziro.llm.capabilities import provider_of_model

    if pinned and provider_of_model(pinned) in (None, provider):
        return pinned
    return get_default_model(provider)
```

with:

```python
def compatible_model(pinned: str | None, provider: str) -> str:
    """The model to use for ``provider``: the pinned model when it belongs to
    ``provider`` (or an unknown vendor), else the provider's default.
    ``pinned`` is resolved through the model-tier token map FIRST (e.g.
    ``"${EXECUTION_MODEL}"`` -> a concrete id for ``provider``), so a tier
    token in a meta.yaml / AgentSpec.llm model field always resolves against
    the ACTIVE provider's own tier default before the provider-match check
    below runs. The single "pin-vs-provider-default" decision shared by
    ``get_agent_llm`` and the runner — keeps provider+model from desyncing
    when an agent pins a model for a different provider than the active one.
    """
    from ziro.llm.capabilities import provider_of_model
    from ziro.llm.model_tiers import resolve_model_token

    pinned = resolve_model_token(pinned, provider)
    if pinned and provider_of_model(pinned) in (None, provider):
        return pinned
    return get_default_model(provider)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_provider_model_coupling.py -v`
Expected: PASS (all tests, old and new — the existing `test_compatible_model_keeps_pin_when_it_matches` etc. are unaffected since literal ids like `"mystery"`/`"minimax/minimax-m3"` never match `TIER_TOKENS`).

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/core/config.py tests/test_provider_model_coupling.py
git commit -m "feat(config): compatible_model resolves \${TIER_MODEL} tokens"
```

---

### Task 4: Wire `get_summary_llm` / `get_reflection_llm`

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/config.py:450-473` (`get_reflection_llm`), `:506-529` (`get_summary_llm`)
- Test: `tests/test_config.py`

**Interfaces:**
- Consumes: `ziro.llm.model_tiers.resolve_model_token` (Task 2).
- Produces: no signature change to either function.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_config.py`:

```python
def test_get_summary_llm_resolves_tier_token(monkeypatch):
    import ziro.core.config as config
    from ziro.compaction.models import CompactionConfig

    monkeypatch.setenv("OPENROUTER_FAST_EXECUTION_MODEL", "cheap/summarizer")
    captured = {}

    def _fake_build_adapter(provider, **kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("ziro.llm.registry.build_adapter", _fake_build_adapter)
    cfg = CompactionConfig(summary_model="${FAST_EXECUTION_MODEL}")
    config.get_summary_llm(cfg, provider="openrouter")
    assert captured["model"] == "cheap/summarizer"


def test_get_reflection_llm_resolves_tier_token(monkeypatch):
    import ziro.core.config as config
    from ziro.memory.models import MemoryConfig

    monkeypatch.setenv("ANTHROPIC_FAST_EXECUTION_MODEL", "claude-cheap")
    captured = {}

    def _fake_build_adapter(provider, **kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("ziro.llm.registry.build_adapter", _fake_build_adapter)
    cfg = MemoryConfig(reflect_model="${FAST_EXECUTION_MODEL}")
    config.get_reflection_llm(cfg, provider="anthropic")
    assert captured["model"] == "claude-cheap"


def test_get_summary_llm_literal_model_passes_through(monkeypatch):
    import ziro.core.config as config
    from ziro.compaction.models import CompactionConfig

    captured = {}
    monkeypatch.setattr(
        "ziro.llm.registry.build_adapter",
        lambda provider, **kwargs: captured.update(kwargs) or object(),
    )
    cfg = CompactionConfig(summary_model="literal/id")
    config.get_summary_llm(cfg, provider="openrouter")
    assert captured["model"] == "literal/id"
```

Confirmed fields exist: `CompactionConfig.summary_model: str | None = None` (`packages/ziro-core/src/ziro/compaction/models.py:48`), `MemoryConfig.reflect_model: str | None = None` (`packages/ziro-core/src/ziro/memory/models.py:90`).

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_config.py -k "tier_token" -v`
Expected: FAIL — `captured["model"]` is the literal unresolved token string, not the resolved id.

- [ ] **Step 3: Implement**

In `get_reflection_llm` (config.py ~450-473), replace:

```python
    from ziro.llm.registry import build_adapter

    return build_adapter(
        provider,
        model=cfg.reflect_model or model or OPENROUTER_MODEL,
        max_tokens=cfg.reflect_max_tokens,
        temperature=0.0,
        retry_cfg=retry_cfg,
    )
```

with:

```python
    from ziro.llm.model_tiers import resolve_model_token
    from ziro.llm.registry import build_adapter

    resolved_provider = provider or get_default_provider()
    return build_adapter(
        provider,
        model=resolve_model_token(cfg.reflect_model or model, resolved_provider) or OPENROUTER_MODEL,
        max_tokens=cfg.reflect_max_tokens,
        temperature=0.0,
        retry_cfg=retry_cfg,
    )
```

In `get_summary_llm` (config.py ~506-529), replace:

```python
    from ziro.llm.registry import build_adapter

    return build_adapter(
        provider,
        model=cfg.summary_model or model or OPENROUTER_MODEL,
        max_tokens=cfg.summary_max_tokens,
        temperature=0.0,
        retry_cfg=retry_cfg,
    )
```

with:

```python
    from ziro.llm.model_tiers import resolve_model_token
    from ziro.llm.registry import build_adapter

    resolved_provider = provider or get_default_provider()
    return build_adapter(
        provider,
        model=resolve_model_token(cfg.summary_model or model, resolved_provider) or OPENROUTER_MODEL,
        max_tokens=cfg.summary_max_tokens,
        temperature=0.0,
        retry_cfg=retry_cfg,
    )
```

Both functions already have `get_default_provider` available in the same module (defined at config.py:50) — no new import needed for that call, only the new `resolve_model_token` import.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_config.py -v` (full file — also re-verifies `test_thread_titles.py`-style callers still work since the public signature is unchanged)
Expected: PASS.

Also run: `pytest tests/test_thread_titles.py -v`
Expected: PASS (unaffected — that file monkeypatches `get_summary_llm` itself, never exercises its internals).

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/core/config.py tests/test_config.py
git commit -m "feat(config): summary/reflection LLMs resolve \${TIER_MODEL} tokens"
```

---

### Task 5: `SpawnPolicy.model_defaults` — the per-subagent-type/provider policy table

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/models.py`
- Test: `tests/test_subagent_model_policy.py` (new)

**Interfaces:**
- Produces: `SubagentModelDefault(BaseModel)` with fields `model: list[str] = []`, `reasoning_effort: str | None = None`; `SpawnPolicy.model_defaults: dict[str, dict[str, SubagentModelDefault]] = {}`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_subagent_model_policy.py`:

```python
"""SpawnPolicy.model_defaults: per-subagent-type/provider model + reasoning
effort policy table (replaces the old <PROVIDER>_SUBAGENT_MODELS CSV)."""

from __future__ import annotations


def test_spawn_policy_model_defaults_empty_by_default():
    from ziro.subagents.models import SpawnPolicy

    assert SpawnPolicy().model_defaults == {}


def test_spawn_policy_parses_model_defaults():
    from ziro.subagents.models import SpawnPolicy, SubagentModelDefault

    data = {
        "model_defaults": {
            "scout": {
                "openrouter": {
                    "model": ["${EXECUTION_MODEL}", "${FAST_EXECUTION_MODEL}"],
                    "reasoning_effort": "medium",
                },
            },
            "default": {"openrouter": {"model": ["${EXECUTION_MODEL}"]}},
        },
    }
    policy = SpawnPolicy(**data)
    scout_entry = policy.model_defaults["scout"]["openrouter"]
    assert isinstance(scout_entry, SubagentModelDefault)
    assert scout_entry.model == ["${EXECUTION_MODEL}", "${FAST_EXECUTION_MODEL}"]
    assert scout_entry.reasoning_effort == "medium"
    default_entry = policy.model_defaults["default"]["openrouter"]
    assert default_entry.model == ["${EXECUTION_MODEL}"]
    assert default_entry.reasoning_effort is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_subagent_model_policy.py -v`
Expected: FAIL with `ImportError: cannot import name 'SubagentModelDefault'`.

- [ ] **Step 3: Implement**

In `packages/ziro-core/src/ziro/subagents/models.py`, insert a new class right before `class SpawnPolicy(BaseModel):` (currently line 20):

```python
class SubagentModelDefault(BaseModel):
    """A provider's default model candidates + reasoning effort for one
    subagent id (or the ``"default"`` fallback key) in ``model_defaults``.
    ``model`` is ordered, first-preferred; each entry may be a ${TIER_MODEL}
    token or a literal model id (resolved by
    ``orchestrator.resolve_subagent_run_config``)."""

    model: list[str] = []
    reasoning_effort: str | None = None
```

Then add a field to `SpawnPolicy`, right after `transcript_max_chars: int = 20000    # cap returned by get_subagent_transcript` (currently line 36):

```python
    # subagent_id (or "default") -> provider -> model candidates + reasoning
    # effort. Precedence in orchestrator.resolve_subagent_run_config: the
    # subagent's own .agent.md field > model_defaults[agent_id][provider] >
    # model_defaults["default"][provider] > tier fallback (${EXECUTION_MODEL}).
    model_defaults: dict[str, dict[str, SubagentModelDefault]] = {}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_subagent_model_policy.py -v`
Expected: PASS.

Also run: `pytest tests/test_subagents.py -v` (SpawnPolicy is used throughout — confirm nothing else broke from the new field)
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/subagents/models.py tests/test_subagent_model_policy.py
git commit -m "feat(subagents): add SpawnPolicy.model_defaults policy table"
```

---

### Task 6: Orchestrator resolves models via policy, not a CSV env var

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py:1-25` (module docstring), `:67-71` (`_GRAPH_CACHE` type), `:129-162` (`get_child_graph`), `:169-180` (insert new function after `_is_allowed_child`), `:276-296` (`run_subagent` candidate resolution)
- Modify: `packages/ziro-core/src/ziro/core/config.py:76-85` (delete `subagent_models`)
- Modify: `tests/test_subagent_failover.py` (update monkeypatch targets + fake signature)
- Delete: `tests/test_subagent_models.py`
- Test: `tests/test_subagent_model_policy.py` (append), `tests/test_subagents.py` (existing graph-cache tests must keep passing)

**Interfaces:**
- Consumes: `ziro.llm.model_tiers.resolve_model_token`, `resolve_tier_model` (Task 2); `ziro.subagents.models.SpawnPolicy` (Task 5).
- Produces: `resolve_subagent_run_config(agent_id: str, provider: str, profile, policy: SpawnPolicy) -> tuple[list[str], str | None]`; `get_child_graph(..., reasoning_effort: str | None = None)` (new keyword param).

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_subagent_model_policy.py`:

```python
def _profile(model=None, reasoning_effort=None):
    return type("P", (), {"model": model, "reasoning_effort": reasoning_effort})()


def test_resolve_prefers_subagent_own_pin(monkeypatch):
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import resolve_subagent_run_config

    profile = _profile(model="literal/id", reasoning_effort="high")
    policy = SpawnPolicy(model_defaults={
        "scout": {"openrouter": {"model": ["${FAST_EXECUTION_MODEL}"], "reasoning_effort": "low"}},
    })
    models, effort = resolve_subagent_run_config("scout", "openrouter", profile, policy)
    assert models == ["literal/id"]
    assert effort == "high"


def test_resolve_falls_back_to_agent_specific_policy_entry(monkeypatch):
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import resolve_subagent_run_config

    monkeypatch.setenv("OPENROUTER_FAST_EXECUTION_MODEL", "cheap/model")
    profile = _profile()
    policy = SpawnPolicy(model_defaults={
        "reflector": {"openrouter": {"model": ["${FAST_EXECUTION_MODEL}"], "reasoning_effort": "low"}},
    })
    models, effort = resolve_subagent_run_config("reflector", "openrouter", profile, policy)
    assert models == ["cheap/model"]
    assert effort == "low"


def test_resolve_falls_back_to_default_policy_entry(monkeypatch):
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import resolve_subagent_run_config

    monkeypatch.setenv("OPENROUTER_EXECUTION_MODEL", "std/model")
    profile = _profile()
    policy = SpawnPolicy(model_defaults={"default": {"openrouter": {"model": ["${EXECUTION_MODEL}"]}}})
    models, effort = resolve_subagent_run_config("scout", "openrouter", profile, policy)
    assert models == ["std/model"]
    assert effort is None


def test_resolve_falls_back_to_tier_when_no_policy(monkeypatch):
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import resolve_subagent_run_config

    monkeypatch.delenv("OPENROUTER_EXECUTION_MODEL", raising=False)
    monkeypatch.setenv("OPENROUTER_MODEL", "fallback/model")
    models, effort = resolve_subagent_run_config("scout", "openrouter", _profile(), SpawnPolicy())
    assert models == ["fallback/model"]
    assert effort is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_subagent_model_policy.py -v`
Expected: the 4 new tests FAIL with `ImportError: cannot import name 'resolve_subagent_run_config'`.

- [ ] **Step 3: Implement — orchestrator.py**

Update the module docstring `packages/ziro-core/src/ziro/subagents/orchestrator.py:21-24` — replace:

```
Provider/model: a child runs on the session's ACTIVE provider
(``config["provider"]``, falling back to ``get_default_provider()``) and walks the
provider's ordered ``config.subagent_models(provider)`` candidate list, failing
over to the next model on any non-recursion, non-interrupt exception.
```

with:

```
Provider/model: a child runs on the session's ACTIVE provider
(``config["provider"]``, falling back to ``get_default_provider()``) and walks
an ordered candidate list resolved by ``resolve_subagent_run_config`` — the
subagent's own ``.agent.md`` pin, else the parent's ``subagent_policy.yaml``
``model_defaults`` table, else a ``${EXECUTION_MODEL}`` tier fallback — failing
over to the next candidate on any non-recursion, non-interrupt exception.
```

Update `_GRAPH_CACHE`'s type annotation (`orchestrator.py:71`) — replace:

```python
_GRAPH_CACHE: dict[tuple[str, str, "str | None", str], object] = {}
```

with:

```python
_GRAPH_CACHE: dict[tuple[str, str, "str | None", str, "str | None"], object] = {}
```

Replace `get_child_graph` (`orchestrator.py:129-162`) entirely:

```python
def get_child_graph(
    agent_id: str,
    parent_rights: set[str],
    *,
    store: "BaseStore",
    checkpointer,
    registry: "ToolRegistry",
    provider: str | None,
    model: str,
    reasoning_effort: str | None = None,
):
    """An already-compiled child graph (cached) for ``agent_id`` under
    ``parent_rights``, built on the ACTIVE ``provider`` + a specific ``model``
    (the orchestrator walks the candidate list and rebuilds per model on failover).
    Reuses the SINGLE ``build_graph`` entry point. Cache key includes
    provider+model+reasoning_effort — two runs on the same model but a
    different resolved effort must not share a cached binding."""
    from ziro.compaction.window import resolve_output_budget
    from ziro.core.config import get_llm

    fp = _fingerprint(parent_rights)
    key = (agent_id, fp, provider, model, reasoning_effort)
    if key not in _GRAPH_CACHE:
        profile = get_subagent_profile(agent_id)
        allowed = resolve_child_allowed(registry, profile.load_tool_policy(), parent_rights)
        child_registry = registry.view(allowed)
        max_out = resolve_output_budget(model, profile.load_compaction_config(), provider)
        child_llm = get_llm(
            model, max_tokens=max_out,
            reasoning_effort=reasoning_effort,
            provider=provider, retry_cfg=profile.load_retry_config(),
        )
        _GRAPH_CACHE[key] = build_graph(
            child_llm, store, checkpointer, registry=child_registry, profile=profile,
            model=model, provider=provider,
        )
    return _GRAPH_CACHE[key]
```

Insert a new function right after `_is_allowed_child` (`orchestrator.py:169-180`, before the `get_child_graph`/"cached child-graph build" section comment — actually place it after that section, right before the "core: run a single child" comment block at `orchestrator.py:~235`):

```python
# ---------------------------------------------------------------------------
# Model + reasoning-effort resolution (policy table, not a CSV failover list)
# ---------------------------------------------------------------------------

def resolve_subagent_run_config(
    agent_id: str, provider: str, profile, policy: SpawnPolicy,
) -> tuple[list[str], str | None]:
    """Ordered model candidates (tier tokens resolved) + reasoning effort for
    spawning ``agent_id`` under ``provider``.

    Precedence, independently for model and reasoning_effort:
      1. The subagent's own ``.agent.md`` frontmatter field, if set (model ->
         wrapped as a 1-item list).
      2. ``policy.model_defaults[agent_id][provider]``.
      3. ``policy.model_defaults["default"][provider]``.
      4. Tier fallback: ``[resolve_tier_model("execution", provider)]`` for
         model, ``None`` (-> the OPENROUTER_REASONING_EFFORT env default
         inside get_llm) for reasoning_effort.
    """
    from ziro.llm.model_tiers import resolve_model_token, resolve_tier_model

    entry = (
        policy.model_defaults.get(agent_id) or policy.model_defaults.get("default") or {}
    ).get(provider)

    if profile.model:
        candidates = [resolve_model_token(profile.model, provider)]
    elif entry and entry.model:
        candidates = [resolve_model_token(m, provider) for m in entry.model]
    else:
        candidates = [resolve_tier_model("execution", provider)]

    reasoning_effort = profile.reasoning_effort
    if reasoning_effort is None and entry is not None:
        reasoning_effort = entry.reasoning_effort

    return candidates, reasoning_effort
```

Replace the candidate-resolution block in `run_subagent` (`orchestrator.py:276-296`) — from:

```python
    # --- active-provider inheritance + ordered-model failover ---
    from ziro.core.config import get_default_provider, subagent_models

    run_id = f"{parent_thread}::sub::{agent_id}::{spawns_used + 1}"
    active_provider = cfg.get("provider") or get_default_provider()
    candidates = subagent_models(active_provider)
    # Skill scope (subagent-only): a child defined via ``*.agent.md`` may declare a
    # ``skills:`` allowlist. Threaded into the child config so its search_skills /
    # load_skill_ref see only those skills. Empty list ⇒ unscoped (full library).
    child_skills = list(getattr(get_subagent_profile(agent_id), "skills", []) or [])
    last_error: Exception | None = None
    for i, model in enumerate(candidates):
        # --- cached compile + isolated, per-attempt thread ---
        child_graph = get_child_graph(
            agent_id, parent_rights, store=spawn_ctx.store,
            checkpointer=spawn_ctx.checkpointer, registry=spawn_ctx.registry,
            provider=active_provider, model=model,
        )
```

to:

```python
    # --- active-provider inheritance + ordered-model failover ---
    from ziro.core.config import get_default_provider

    run_id = f"{parent_thread}::sub::{agent_id}::{spawns_used + 1}"
    active_provider = cfg.get("provider") or get_default_provider()
    child_profile = get_subagent_profile(agent_id)
    candidates, reasoning_effort = resolve_subagent_run_config(
        agent_id, active_provider, child_profile, policy
    )
    # Skill scope (subagent-only): a child defined via ``*.agent.md`` may declare a
    # ``skills:`` allowlist. Threaded into the child config so its search_skills /
    # load_skill_ref see only those skills. Empty list ⇒ unscoped (full library).
    child_skills = list(getattr(child_profile, "skills", []) or [])
    last_error: Exception | None = None
    for i, model in enumerate(candidates):
        # --- cached compile + isolated, per-attempt thread ---
        child_graph = get_child_graph(
            agent_id, parent_rights, store=spawn_ctx.store,
            checkpointer=spawn_ctx.checkpointer, registry=spawn_ctx.registry,
            provider=active_provider, model=model, reasoning_effort=reasoning_effort,
        )
```

- [ ] **Step 4: Implement — delete `config.subagent_models`**

In `packages/ziro-core/src/ziro/core/config.py`, delete the `subagent_models` function (currently lines 76-85):

```python
def subagent_models(provider: str | None = None) -> list[str]:
    """Ordered candidate models for a subagent under ``provider`` (default: the
    global default provider), best-first. Reads ``<PROVIDER>_SUBAGENT_MODELS``
    (comma-separated) from env; empty/unset → ``[get_default_model(provider)]`` so
    there is always at least one. This list is both the model preference and the
    failover chain the orchestrator walks."""
    prov = provider or get_default_provider()
    raw = os.getenv(f"{prov.upper()}_SUBAGENT_MODELS", "")
    models = [m.strip() for m in raw.split(",") if m.strip()]
    return models or [get_default_model(prov)]
```

Delete it entirely (the blank line before `compatible_model` stays, so `compatible_model` directly follows `get_default_model`).

- [ ] **Step 5: Delete the retired test file**

```bash
git rm tests/test_subagent_models.py
```

- [ ] **Step 6: Update `tests/test_subagent_failover.py`**

Replace the whole file content:

```python
"""Subagent model failover: first candidate errors → next is used; all error → status=error."""

from __future__ import annotations

import pytest

from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, run_subagent


class _Graph:
    def __init__(self, model, boom): self.model, self.boom = model, boom
    async def ainvoke(self, state, config):
        if self.boom:
            raise RuntimeError(f"model {self.model} unavailable")
        from langchain_core.messages import AIMessage
        return {"messages": [AIMessage(content=f"done by {self.model}")]}


@pytest.fixture
def _wire(monkeypatch):
    built = []
    def _fake_child_graph(agent_id, parent_rights, *, store, checkpointer, registry,
                          provider, model, reasoning_effort=None):
        built.append((provider, model))
        # first model errors, the rest succeed
        return _Graph(model, boom=(model == "m/fail"))
    monkeypatch.setattr("ziro.subagents.orchestrator.get_child_graph", _fake_child_graph)
    monkeypatch.setattr("ziro.subagents.orchestrator.resolve_parent_rights", lambda *a, **k: set())
    monkeypatch.setattr("ziro.subagents.orchestrator._is_allowed_child", lambda *a, **k: True)
    monkeypatch.setattr("ziro.subagents.orchestrator.get_subagent_profile",
                        lambda aid: type("P", (), {"skills": [], "model": None, "reasoning_effort": None})())
    monkeypatch.setattr("ziro.subagents.orchestrator._persist_transcript", lambda *a, **k: None)
    return built


async def test_failover_to_second_model(_wire, monkeypatch):
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.resolve_subagent_run_config",
        lambda *a, **k: (["m/fail", "m/ok"], None),
    )
    ctx = SpawnContext(llm=None, store=object(), checkpointer=None, registry=object(), parent_core=[])
    cfg = {"configurable": {"thread_id": "t", "provider": "openrouter"}}
    res = await run_subagent("scout", "do it", state={}, config=cfg,
                             spawn_ctx=ctx, policy=SpawnPolicy())
    assert res.status == "completed"
    assert "m/ok" in res.summary            # the second model produced the answer
    assert _wire == [("openrouter", "m/fail"), ("openrouter", "m/ok")]


async def test_all_models_fail_returns_error(_wire, monkeypatch):
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.resolve_subagent_run_config",
        lambda *a, **k: (["m/fail", "m/fail"], None),
    )
    ctx = SpawnContext(llm=None, store=object(), checkpointer=None, registry=object(), parent_core=[])
    cfg = {"configurable": {"thread_id": "t", "provider": "openrouter"}}
    res = await run_subagent("scout", "do it", state={}, config=cfg,
                             spawn_ctx=ctx, policy=SpawnPolicy())
    assert res.status == "error"


async def test_provider_round_trips_from_a_real_runner_config(_wire, monkeypatch):
    """End-to-end wire: the provider key ``TurnRunner._build_config`` WRITES is the
    same key ``run_subagent`` READS. Uses a REAL runner config (not a hand-built
    dict), with the runner's active provider deliberately DIFFERENT from the global
    default — so a one-sided rename of the ``"provider"`` key would fall through to
    the default and fail this assertion, even though the per-side unit tests (which
    each hardcode ``"provider"``) would still pass."""
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "anthropic")
    monkeypatch.setattr("ziro.core.config.get_default_model", lambda p=None: "x/default")
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.resolve_subagent_run_config",
        lambda *a, **k: (["m/ok"], None),
    )
    monkeypatch.setattr("ziro.state.threads_index.thread_llm", lambda tid: (None, None))

    from ziro.io.attachments import AttachmentConfig
    from ziro.runtime.runner import TurnRunner

    class _P:
        agent_id = "default"; enabled = True; provider = None; model = None
        reasoning_effort = None
        def load_attachment_config(self):
            return AttachmentConfig()

    # A provider OVERRIDE → active_provider ("openrouter") ≠ get_default_provider() ("anthropic").
    r = TurnRunner("u", agent=None, thread_id="u_default_zz", interactive=True,
                   provider="openrouter", profile=_P())
    assert r.active_provider == "openrouter"
    cfg = r._build_config()  # the REAL session config the graph runs under

    ctx = SpawnContext(llm=None, store=object(), checkpointer=None, registry=object(), parent_core=[])
    res = await run_subagent("scout", "do it", state={}, config=cfg,
                             spawn_ctx=ctx, policy=SpawnPolicy())
    assert res.status == "completed"
    # The child graph was built on the provider READ from the runner's real config —
    # "openrouter", NOT the "anthropic" default fallback → the two sides are wired.
    assert _wire == [("openrouter", "m/ok")]
```

(Only 3 changes from the original: the `_fake_child_graph` signature gains `reasoning_effort=None`; the `get_subagent_profile` stub gains `"model": None, "reasoning_effort": None`; every `monkeypatch.setattr("ziro.core.config.subagent_models", ...)` becomes `monkeypatch.setattr("ziro.subagents.orchestrator.resolve_subagent_run_config", lambda *a, **k: (candidates, None))`.)

- [ ] **Step 7: Run tests to verify everything passes**

Run: `pytest tests/test_subagent_model_policy.py tests/test_subagent_failover.py tests/test_subagents.py tests/test_config.py tests/test_provider_model_coupling.py -v`
Expected: PASS (no `test_subagent_models.py` in the list — it's deleted).

Run: `pytest tests/ -k "subagent" -v` as a broader sweep.
Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add packages/ziro-core/src/ziro/subagents/orchestrator.py packages/ziro-core/src/ziro/core/config.py \
        tests/test_subagent_model_policy.py tests/test_subagent_failover.py
git commit -m "feat(subagents): resolve model+effort via policy table, retire SUBAGENT_MODELS CSV"
```

---

### Task 7: Shipped subagents get explicit tier pins; one real policy example

**Files:**
- Modify: `packages/ziro-core/src/ziro/agents/.subagents/scout.agent.md`
- Modify: `packages/ziro-core/src/ziro/agents/.subagents/reflector.agent.md`
- Modify: `packages/ziro-core/src/ziro/agents/default/subagent_policy.yaml`

**Interfaces:** none (config-only; behavior verified manually + by Task 6's tests, which already cover the resolver these files feed).

- [ ] **Step 1: Update `scout.agent.md` frontmatter**

In `packages/ziro-core/src/ziro/agents/.subagents/scout.agent.md`, replace line 5:

```
# model: inherited — subagents run on the active provider's <PROVIDER>_SUBAGENT_MODELS list
```

with:

```
model: ${EXECUTION_MODEL}
```

- [ ] **Step 2: Update `reflector.agent.md` frontmatter**

In `packages/ziro-core/src/ziro/agents/.subagents/reflector.agent.md`, replace line 5:

```
# model: inherited — subagents run on the active provider's <PROVIDER>_SUBAGENT_MODELS list
```

with:

```
model: ${FAST_EXECUTION_MODEL}
reasoning_effort: low
```

- [ ] **Step 3: Add a `model_defaults` example to the default agent's subagent policy**

In `packages/ziro-core/src/ziro/agents/default/subagent_policy.yaml`, append:

```yaml

# Per-subagent-type, per-provider model + reasoning-effort defaults, used only
# when a subagent's own *.agent.md doesn't pin a model (scout/reflector above
# already pin one — this is a fallback for future/custom subagents spawned
# under this agent that don't). "default" applies to any subagent id not
# listed explicitly.
model_defaults:
  default:
    openrouter: { model: ["${EXECUTION_MODEL}"] }
    anthropic: { model: ["${EXECUTION_MODEL}"] }
```

- [ ] **Step 4: Verify parsing**

Run: `pytest tests/test_subagent_md.py tests/test_subagent_model_policy.py -v`
Expected: PASS (these files are only read by real filesystem lookups in a couple of integration-style tests not covered above; the unit tests use synthetic tmp_path fixtures and are unaffected — this step is a sanity check, not a new test).

Also run a manual parse check:

```bash
python -c "
from ziro.core.agent_profiles import get_subagent_profile
p = get_subagent_profile('scout')
print(p.model, p.reasoning_effort)
p = get_subagent_profile('reflector')
print(p.model, p.reasoning_effort)
"
```

Expected output:
```
${EXECUTION_MODEL} None
${FAST_EXECUTION_MODEL} low
```

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/agents/.subagents/scout.agent.md \
        packages/ziro-core/src/ziro/agents/.subagents/reflector.agent.md \
        packages/ziro-core/src/ziro/agents/default/subagent_policy.yaml
git commit -m "feat(subagents): pin scout/reflector to explicit model tiers"
```

---

### Task 8: Wizard + Settings — per-tier model pickers (Settings-reachable, not first-run)

**Design note:** the 3 tier sections are reachable ONLY via `SettingsScreen` (as new rows, each opening a single-section `WizardScreen`) — they are deliberately NOT added to the default `WIZARD_SECTIONS` first-run sequence. Inserting them into the mandatory first-run flow would (a) lengthen first-run setup for every user for what is an advanced/optional tuning knob, and (b) break ~8 existing tests in `tests/test_onboarding_screens.py` that assert exact section-count/ordering through the default flow (e.g. `test_wizard_esc_skips_optional_not_key`'s "model / theme / advanced — Esc walks through each remaining one" with exactly 3 presses). This mirrors how "provider"/"key"/"model"/"theme"/"advanced" are each already independently reachable via Settings without being re-ordered in the first-run tuple.

**Files:**
- Modify: `app/tui/screens/wizard.py`
- Test: `tests/test_onboarding_screens.py`

**Interfaces:**
- Consumes: `ziro.state.env_store.MODEL_TIERS`, `PROVIDER_ENV`, `tier_env_var` (Task 1); `ziro.core.config.get_default_model` (existing).
- Produces: `TIER_SECTIONS: tuple[str, ...]` (module constant); `WizardScreen(sections=(f"{tier}_model",))` becomes a valid single-section screen for each tier; new `_SETTINGS_ROWS` entries.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_onboarding_screens.py`:

```python
async def test_wizard_tier_section_prefills_from_env(iso, monkeypatch):
    from textual.widgets import Input

    from app.tui.screens import wizard as wz

    monkeypatch.setenv("OPENROUTER_EXECUTION_MODEL", "pre/filled")
    app = _Host(lambda: wz.WizardScreen(sections=("execution_model",)))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        assert app.screen.query_one("#wizard-model-input", Input).value == "pre/filled"


async def test_wizard_tier_section_persists_custom_id(iso):
    from textual.widgets import Input

    from app.onboarding import env_store
    from app.tui.screens import wizard as wz

    app = _Host(lambda: wz.WizardScreen(sections=("planning_model",)))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        app.screen.query_one("#wizard-model-input", Input).value = "big/reasoner"
        await pilot.press("enter")
        await pilot.pause()
    assert app.result is True
    assert env_store.read_env_file()["OPENROUTER_PLANNING_MODEL"] == "big/reasoner"


async def test_wizard_tier_section_blank_leaves_env_unset(iso):
    from app.onboarding import env_store
    from app.tui.screens import wizard as wz

    app = _Host(lambda: wz.WizardScreen(sections=("fast_execution_model",)))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("enter")  # blank submit
        await pilot.pause()
    assert app.result is True
    assert "OPENROUTER_FAST_EXECUTION_MODEL" not in env_store.read_env_file()


async def test_wizard_default_flow_still_ends_at_advanced(iso, monkeypatch):
    """Regression: tier sections must NOT be part of the default first-run
    sequence — Esc through model must land on theme next, exactly as before."""
    from app.tui.screens import wizard as wz

    async def fake_check(provider, key, *, transport=None):
        return "ok"

    monkeypatch.setattr(wz, "check_provider_key", fake_check)
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")         # skip provider (keeps default)
        await pilot.pause()
        app.screen.query_one("#wizard-key-input").focus()
        for ch in "sk-x":
            await pilot.press(ch)
        await pilot.press("enter")          # key saved → model section
        await pilot.pause()
        assert app.screen._section() == "model"
        await pilot.press("escape")         # model → theme (UNCHANGED — no tier sections in between)
        await pilot.pause()
        assert app.screen._section() == "theme"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_onboarding_screens.py -k "tier_section or default_flow_still_ends" -v`
Expected: the 3 new tier tests FAIL (`sec == "model"` branch doesn't match `"execution_model"`/`"planning_model"`/`"fast_execution_model"` → `KeyError` on `_TITLES[sec]`); `test_wizard_default_flow_still_ends_at_advanced` PASSES already (nothing changed yet) — kept as the regression pin this task must not break.

- [ ] **Step 3: Implement**

In `app/tui/screens/wizard.py`, update the import line (currently line 19):

```python
from ziro.state.env_store import persist_env, resolve_api_key
```

to:

```python
import os

from ziro.state.env_store import MODEL_TIERS, PROVIDER_ENV, persist_env, resolve_api_key, tier_env_var
```

(`import os` goes with the stdlib imports at the top of the file, alongside `from typing import ClassVar` — place it as the first line under `from __future__ import annotations`.)

Update `WIZARD_SECTIONS` and add `TIER_SECTIONS` (currently line 23):

```python
WIZARD_SECTIONS: tuple[str, ...] = ("provider", "key", "model", "theme", "advanced")
```

to:

```python
WIZARD_SECTIONS: tuple[str, ...] = ("provider", "key", "model", "theme", "advanced")
# Model-tier sections ("planning_model", "execution_model", "fast_execution_model")
# are Settings-only — reachable via WizardScreen(sections=(tier_section,)) from
# SettingsScreen (see _SETTINGS_ROWS below), never part of the default
# first-run sequence above (keeps first-run setup short; tier defaults are an
# advanced, later tweak).
TIER_SECTIONS: tuple[str, ...] = tuple(f"{tier}_model" for tier in MODEL_TIERS)


def _model_env_var(provider: str, sec: str) -> str:
    """The env var a model-ish wizard section writes: "model" -> <PROVIDER>_MODEL,
    "<tier>_model" -> <PROVIDER>_<TIER>_MODEL."""
    if sec == "model":
        return PROVIDER_ENV[provider]["model"]
    return tier_env_var(provider, sec[: -len("_model")])
```

Update `_TITLES` (currently lines 37-43):

```python
_TITLES = {
    "provider": "LLM provider  ·  Esc to skip",
    "key": "API key  ·  required",
    "model": "Default model  ·  Esc to skip",
    "theme": "Theme  ·  Esc to skip",
    "advanced": "Langfuse & database  ·  Esc to skip",
}
```

to:

```python
_TITLES = {
    "provider": "LLM provider  ·  Esc to skip",
    "key": "API key  ·  required",
    "model": "Default model  ·  Esc to skip",
    **{
        f"{tier}_model": f"{tier.replace('_', ' ').title()} Model  ·  Esc to skip"
        for tier in MODEL_TIERS
    },
    "theme": "Theme  ·  Esc to skip",
    "advanced": "Langfuse & database  ·  Esc to skip",
}
```

In `_show_section` (currently `wizard.py:156-169`), replace:

```python
        elif sec == "model":
            self._all_models = _load_model_ids(self._provider)
            hint = (
                "Type to filter the live model list, pick one, or type a custom id — Enter:"
                if self._all_models
                else "Catalog unavailable — type a model id (Enter), or Esc to skip:"
            )
            body.mount(Static(hint))
            body.mount(Input(placeholder="filter or custom model id",
                              id="wizard-model-input"))
            # markup=False: model ids are external catalog data, not code markup.
            body.mount(OptionList(id="wizard-model-list", markup=False))
            self._refresh_model_options("")
            self.query_one("#wizard-model-input", Input).focus()
```

with:

```python
        elif sec == "model" or sec in TIER_SECTIONS:
            self._all_models = _load_model_ids(self._provider)
            env_var = _model_env_var(self._provider, sec)
            current = os.environ.get(env_var, "")
            if sec == "model":
                hint = (
                    "Type to filter the live model list, pick one, or type a custom id — Enter:"
                    if self._all_models
                    else "Catalog unavailable — type a model id (Enter), or Esc to skip:"
                )
            else:
                from ziro.core.config import get_default_model

                fallback = get_default_model(self._provider)
                hint = (
                    f"Optional — blank uses '{fallback}' (this provider's default model) "
                    "for this tier. Type to filter, pick, or type a custom id — Enter:"
                )
            body.mount(Static(hint))
            body.mount(Input(value=current, placeholder="filter or custom model id",
                              id="wizard-model-input"))
            # markup=False: model ids are external catalog data, not code markup.
            body.mount(OptionList(id="wizard-model-list", markup=False))
            self._refresh_model_options(current)
            self.query_one("#wizard-model-input", Input).focus()
```

In `on_input_changed` (currently `wizard.py:273-278`), replace:

```python
        if event.input.id == "wizard-model-input" and self._section() == "model":
            self._refresh_model_options(event.value)
```

with:

```python
        if event.input.id == "wizard-model-input" and (
            self._section() == "model" or self._section() in TIER_SECTIONS
        ):
            self._refresh_model_options(event.value)
```

In `on_input_submitted` (currently `wizard.py:292-299`), replace:

```python
        elif event.input.id == "wizard-model-input" and sec == "model":
            from ziro.state.env_store import PROVIDER_ENV

            model = event.value.strip()
            if model:
                persist_env({PROVIDER_ENV[self._provider]["model"]: model})
                self.sections_changed.add("model")
            self._advance()
```

with:

```python
        elif event.input.id == "wizard-model-input" and (sec == "model" or sec in TIER_SECTIONS):
            model = event.value.strip()
            if model:
                persist_env({_model_env_var(self._provider, sec): model})
                self.sections_changed.add(sec)
            self._advance()
```

In `on_option_list_option_selected` (currently `wizard.py:329-334`), replace:

```python
        elif sec == "model" and event.option_list.id == "wizard-model-list":
            from ziro.state.env_store import PROVIDER_ENV

            persist_env({PROVIDER_ENV[self._provider]["model"]: str(event.option.id)})
            self.sections_changed.add("model")
            self._advance()
```

with:

```python
        elif (sec == "model" or sec in TIER_SECTIONS) and event.option_list.id == "wizard-model-list":
            persist_env({_model_env_var(self._provider, sec): str(event.option.id)})
            self.sections_changed.add(sec)
            self._advance()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_onboarding_screens.py -v`
Expected: PASS (all tests — the new ones AND every pre-existing default-flow test, since `WIZARD_SECTIONS` itself is untouched).

- [ ] **Step 5: Commit**

```bash
git add app/tui/screens/wizard.py tests/test_onboarding_screens.py
git commit -m "feat(wizard): per-tier model pickers (Settings-reachable)"
```

---

### Task 9: SettingsScreen rows for the 3 tiers

**Files:**
- Modify: `app/tui/screens/wizard.py:368-374` (`_SETTINGS_ROWS`)
- Test: `tests/test_onboarding_screens.py`

**Interfaces:**
- Consumes: `MODEL_TIERS`, `TIER_SECTIONS` (Task 8, same file).

- [ ] **Step 1: Write the failing test**

Append to `tests/test_onboarding_screens.py`:

```python
async def test_settings_screen_opens_tier_row(iso):
    from app.tui.screens import wizard as wz

    app = _Host(lambda: wz.SettingsScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("down", "down", "down", "enter")  # 4th row = first tier row
        await pilot.pause()
        assert isinstance(app.screen, wz.WizardScreen)
        assert app.screen._sections == ["planning_model"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_onboarding_screens.py -k test_settings_screen_opens_tier_row -v`
Expected: FAIL — the 4th row is currently `"theme"`, not a tier row, so `app.screen._sections == ["theme"]`.

- [ ] **Step 3: Implement**

Replace `_SETTINGS_ROWS` (`wizard.py:368-374`):

```python
_SETTINGS_ROWS = [
    ("provider", "LLM provider — default provider + its key + model"),
    ("key", "API key — the default provider's credential (validated)"),
    ("model", "Default model — for the default provider"),
    ("theme", "Theme — live preview + persisted"),
    ("advanced", "Langfuse & database — DATABASE_URL applies next launch"),
]
```

with:

```python
_SETTINGS_ROWS = [
    ("provider", "LLM provider — default provider + its key + model"),
    ("key", "API key — the default provider's credential (validated)"),
    ("model", "Default model — for the default provider"),
    *[
        (
            f"{tier}_model",
            f"{tier.replace('_', ' ').title()} model — tier default for the current provider",
        )
        for tier in MODEL_TIERS
    ],
    ("theme", "Theme — live preview + persisted"),
    ("advanced", "Langfuse & database — DATABASE_URL applies next launch"),
]
```

No change needed to `SettingsScreen.on_option_list_option_selected` — its existing `sections = ("provider", "key", "model") if section == "provider" else (section,)` already handles any other row id (including the 3 new tier ids) via the `else` branch.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_onboarding_screens.py -v`
Expected: PASS (full file, including `test_settings_screen_menu_opens_section` / `test_settings_screen_edit_dismisses_section_name`, which target the "model" row by position — index 2, still unchanged since tier rows are appended AFTER it).

- [ ] **Step 5: Commit**

```bash
git add app/tui/screens/wizard.py tests/test_onboarding_screens.py
git commit -m "feat(settings): expose model-tier rows in the Settings menu"
```

---

### Task 10: `CLAUDE.md` — document the new model-tier / policy system

**Files:**
- Modify: `CLAUDE.md:601-608`

**Interfaces:** none (documentation only).

- [ ] **Step 1: Replace the outdated bullet**

Replace `CLAUDE.md:601-608`:

```
- **Provider-inherited model + failover** — a subagent runs on the session's
  ACTIVE provider (carried in `RunnableConfig["configurable"]["provider"]`), not a
  hardcoded/global one, and picks its model from `config.subagent_models(provider)`
  (the ordered `<PROVIDER>_SUBAGENT_MODELS` env list, best-first; unset → the
  provider default). `run_subagent` walks that list — building the child graph per
  `(provider, model)` on a fresh per-attempt thread and **failing over** to the
  next model when a call errors (`GraphRecursionError`/`GraphBubbleUp` excepted).
  `.agent.md` files no longer pin `model:`.
```

with:

```
- **Provider-inherited model + policy-based failover** — a subagent runs on the
  session's ACTIVE provider (carried in `RunnableConfig["configurable"]["provider"]`),
  not a hardcoded/global one. Its model candidates + reasoning effort are resolved
  by `orchestrator.resolve_subagent_run_config`: the subagent's own `*.agent.md`
  `model:`/`reasoning_effort:` pin, else the parent's `subagent_policy.yaml`
  `model_defaults[agent_id][provider]`, else `model_defaults["default"][provider]`,
  else a `${EXECUTION_MODEL}` tier fallback (see Model Tiers below). `run_subagent`
  walks the resulting candidate list — building the child graph per
  `(provider, model, reasoning_effort)` on a fresh per-attempt thread and
  **failing over** to the next candidate when a call errors
  (`GraphRecursionError`/`GraphBubbleUp` excepted). The old `<PROVIDER>_SUBAGENT_MODELS`
  CSV env var is retired.
- **Model Tiers** — three role-based per-provider default models: `planning`,
  `execution`, `fast_execution` (`ziro/state/env_store.py`'s `MODEL_TIERS`,
  extensible by appending a tier name). Each resolves from
  `<PROVIDER>_<TIER>_MODEL` (derived via `tier_env_var`, e.g.
  `OPENROUTER_EXECUTION_MODEL`), collapsing to `<PROVIDER>_MODEL` when unset.
  A `${TIER_MODEL}` token (e.g. `${EXECUTION_MODEL}`) is a whole-value match
  usable in any `model:` field — a main agent's `meta.yaml`, a subagent's
  `*.agent.md`, or code-first `AgentSpec.llm` — resolved against whichever
  provider is active at build time (`ziro/llm/model_tiers.py`, wired through
  `config.compatible_model`/`get_summary_llm`/`get_reflection_llm`). Reachable
  in the TUI via `/settings` → Planning/Execution/Fast Execution Model rows
  (prefilled from env, or pick from the live provider catalog); adding a
  provider or a tier needs no per-name code anywhere in this chain.
```

- [ ] **Step 2: Commit**

```bash
git add CLAUDE.md
git commit -m "docs: describe model tiers + subagent model policy table"
```

- [ ] **Step 3: Full-suite verification**

Run: `pytest tests/ -v`
Expected: PASS (whole suite — catches any cross-file regression the per-task runs above didn't isolate).

Run: `mypy .`
Expected: no new errors introduced by this plan's changes (pre-existing errors elsewhere, if any, are out of scope).

---

## Post-plan notes (not implemented here — flag to the user)

- The REPL's `/settings` command (`app/commands/builtins.py:514`, `_settings`) is a separate, older, OpenRouter-only numbered menu — it is NOT provider-aware today (no `anthropic` key/model support at all). Extending it to expose the 3 new tiers would mean first making it provider-aware, which is a materially bigger, unrelated refactor. Not in scope for this plan; the TUI Settings screen (Tasks 8-9) is the primary, already provider-aware path.
- No wizard/settings exposure was added to the plain console first-run flow (`app/onboarding/prompts.py::_wizard_console`) for the same reason as Task 8's design note — it would extend the MANDATORY first-run console sequence (it has no separate "Settings" mode to host an optional add-on), breaking `tests/test_onboarding_prompts.py`'s exact input-sequence tests. The tier env vars remain settable by hand-editing `.env` / `~/.ziro/.env` in console-only environments.
