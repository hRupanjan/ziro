# Multi-Provider Selection + Native Anthropic Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship a native Anthropic provider and a provider-aware setup — a global default provider (`ZIRO_LLM_PROVIDER`), per-provider keys/models, a provider-first wizard, and provider-scoped-vs-generic env naming.

**Architecture:** A `config.py`/`env_store.py` layer resolves a *global default provider* that agents without a pinned `meta.yaml provider:` fall back to. The inert `anthropic` scaffold is wired over `langchain_anthropic.ChatAnthropic` (mirroring `OpenrouterAdapter`) and registered. The first-run wizard + `/settings` + console renderer lead with provider selection, then a provider-aware key + model. Cross-provider env knobs move to `ZIRO_*` (old `OPENROUTER_*` names read as fallback).

**Tech Stack:** Python 3.12, `langchain-anthropic` (new) + `langchain-openai`, `pydantic` (`SecretStr`), `httpx`, Textual, `pytest`, `uv`, `mypy`.

## Global Constraints

- All engine source under `packages/ziro-core/src/ziro/`; frontends under `app/`; tests under `tests/`. New engine code imports `ziro.*`, never `app.*`.
- `ziro/state/env_store.py` and `app/onboarding/*` and `app/tui/screens/wizard.py` are **config-free** (must not import `ziro.core.config` at module level) and **torch-free**.
- The registry / capabilities / adapter contracts from 2026-07-07 are unchanged except: register `anthropic`, add `available_providers()`. `ProviderSpec.adapter_loader` is a lazy thunk (only `build_adapter` loads a provider SDK).
- **Env naming:** provider-specific → `<PROVIDER>_*`; cross-provider knobs → `ZIRO_*`. Renamed generic vars (`ZIRO_REASONING_EFFORT`, `ZIRO_MAX_RETRIES`, `ZIRO_RETRY_BASE_DELAY`) read the old `OPENROUTER_*` name as a fallback. `OPENROUTER_API_KEY`/`OPENROUTER_MODEL` unchanged.
- **Default provider:** `ZIRO_LLM_PROVIDER` (default `"openrouter"`); an unknown value degrades to `"openrouter"`, never crashes.
- **Provider→env mapping** lives in `env_store.PROVIDER_ENV` (config-free), the single source both the wizard and config read.
- **Anthropic adapter:** wrap `langchain_anthropic.ChatAnthropic` like `OpenrouterAdapter` wraps `ChatOpenAI`; `ChatAnthropic` imported function-locally in `build()`. `max_tokens` is required (fallback to catalog `max_completion_tokens` or 4096); reasoning-effort → `thinking={"type":"enabled","budget_tokens":B}` (`low→1024, medium→4096, high→16384`, `max_tokens>budget`), and `temperature` is dropped when thinking is enabled.
- Test runner: `OPENROUTER_API_KEY=sk-test uv run pytest <path> -v` (the `OPENROUTER_API_KEY` env var avoids a pre-existing `test_config` isolation quirk). Type check: `uv run mypy <paths>` (repo has pre-existing mypy debt; only assert no NEW errors in touched files).
- Commit after each task; work on the current branch. `.vscode/launch.json` may be mutated by `test_launch_sync` (known flake) — revert it, don't commit it.

---

## File Structure

**Create:**
- `tests/test_anthropic_adapter.py`, `tests/test_anthropic_catalog.py`

**Modify (engine):**
- `packages/ziro-core/src/ziro/state/env_store.py` — `PROVIDER_ENV`, `DEFAULT_PROVIDER_ENV`, `USER_ENV_KEYS`, provider-aware `api_key_present`
- `packages/ziro-core/src/ziro/core/config.py` — `get_default_provider`, provider-aware `get_default_model`, `provider_api_key`, `PROVIDER_DEFAULT_MODEL`, `ZIRO_*` env renames, `get_agent_llm` global-default resolution
- `packages/ziro-core/src/ziro/llm/registry.py` — `available_providers()`, register `anthropic`
- `packages/ziro-core/src/ziro/llm/providers/anthropic/catalog.py` — live `/v1/models` fetch + disk cache
- `packages/ziro-core/src/ziro/llm/providers/anthropic/adapter.py` — wire `ChatAnthropic`
- `packages/ziro-core/src/ziro/llm/providers/anthropic/__init__.py` — `stub=False`
- `packages/ziro-core/pyproject.toml` — add `langchain-anthropic`

**Modify (frontend):**
- `app/onboarding/validate.py` — `check_provider_key`
- `app/tui/screens/wizard.py` — provider section, provider-aware key/model, `SettingsScreen` provider row
- `app/onboarding/prompts.py` — console provider prompt + provider-aware key/model
- `.env.example` — rewrite into `ZIRO_*` / OpenRouter / Anthropic sections
- `CLAUDE.md` — note the global default provider + anthropic live provider

**Modify (tests):**
- `tests/test_config.py`, `tests/test_llm_factory.py`, `tests/test_onboarding_screens.py`, `tests/test_instant_tui.py`

---

### Task 1: Provider→env mapping + provider-aware key gate (`env_store.py`)

**Files:**
- Modify: `packages/ziro-core/src/ziro/state/env_store.py`
- Test: `tests/test_env_store_providers.py` (create)

**Interfaces:**
- Produces: `DEFAULT_PROVIDER_ENV = "ZIRO_LLM_PROVIDER"`; `PROVIDER_ENV: dict[str, dict[str,str]]` (`provider → {"key","model"}`); `api_key_present(provider: str | None = None) -> bool`; `USER_ENV_KEYS` extended.

- [ ] **Step 1: Write the failing test**

Create `tests/test_env_store_providers.py`:

```python
"""Provider→env mapping + provider-aware key presence."""

from __future__ import annotations


def test_provider_env_mapping():
    from ziro.state.env_store import PROVIDER_ENV

    assert PROVIDER_ENV["openrouter"] == {"key": "OPENROUTER_API_KEY", "model": "OPENROUTER_MODEL"}
    assert PROVIDER_ENV["anthropic"] == {"key": "ANTHROPIC_API_KEY", "model": "ANTHROPIC_MODEL"}


def test_api_key_present_defaults_to_ziro_provider(monkeypatch):
    from ziro.state import env_store

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "anthropic")
    assert env_store.api_key_present() is False
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    assert env_store.api_key_present() is True
    # explicit provider arg overrides the default-provider env
    assert env_store.api_key_present("openrouter") is False


def test_api_key_present_unknown_provider_falls_back_to_openrouter(monkeypatch):
    from ziro.state import env_store

    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "bogus")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or")
    assert env_store.api_key_present() is True  # bogus → openrouter
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_env_store_providers.py -v`
Expected: FAIL (`ImportError: cannot import name 'PROVIDER_ENV'`).

- [ ] **Step 3: Implement**

In `packages/ziro-core/src/ziro/state/env_store.py`, extend `USER_ENV_KEYS` and add the mapping + provider-aware gate. Replace the `USER_ENV_KEYS` tuple and the `api_key_present` function:

```python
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
)

# The global default-provider selector, and each provider's key/model env names.
# This is the config-free single source of truth the wizard AND config read.
DEFAULT_PROVIDER_ENV = "ZIRO_LLM_PROVIDER"
PROVIDER_ENV: dict[str, dict[str, str]] = {
    "openrouter": {"key": "OPENROUTER_API_KEY", "model": "OPENROUTER_MODEL"},
    "anthropic": {"key": "ANTHROPIC_API_KEY", "model": "ANTHROPIC_MODEL"},
}


def default_provider() -> str:
    """The global default provider from env; unknown → openrouter (never crash)."""
    p = os.environ.get(DEFAULT_PROVIDER_ENV, "openrouter")
    return p if p in PROVIDER_ENV else "openrouter"
```

Then replace `api_key_present`:

```python
def api_key_present(provider: str | None = None) -> bool:
    """True when the API key for ``provider`` (default: the global default
    provider) is resolvable from any env layer."""
    load_env_layers()
    prov = provider if provider in PROVIDER_ENV else default_provider()
    return bool(os.environ.get(PROVIDER_ENV[prov]["key"]))
```

(Note: `provider=None` is not in `PROVIDER_ENV`, so it falls through to `default_provider()`.)

- [ ] **Step 4: Run to verify it passes**

Run: `uv run pytest tests/test_env_store_providers.py -v`
Expected: PASS (3 passed).

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/state/env_store.py tests/test_env_store_providers.py
git commit -m "feat(env): provider->env mapping + provider-aware api_key_present"
```

---

### Task 2: Global default provider + env renames (`config.py`)

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/config.py`
- Test: `tests/test_config.py` (extend)

**Interfaces:**
- Consumes: `env_store.PROVIDER_ENV`, `env_store.default_provider` (Task 1).
- Produces: `get_default_provider() -> str`; `get_default_model(provider: str | None = None) -> str`; `provider_api_key(provider: str) -> str`; `PROVIDER_DEFAULT_MODEL: dict[str,str]`. `get_reasoning_effort_default()` reads `ZIRO_*` ‖ `OPENROUTER_*`. `load_retry_config()` reads `ZIRO_*` ‖ `OPENROUTER_*`. `get_agent_llm` resolves the global default provider + model.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_config.py`:

```python
def test_get_default_provider_env_and_fallback(monkeypatch):
    import ziro.core.config as config

    monkeypatch.delenv("ZIRO_LLM_PROVIDER", raising=False)
    assert config.get_default_provider() == "openrouter"
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "anthropic")
    assert config.get_default_provider() == "anthropic"
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "bogus")
    assert config.get_default_provider() == "openrouter"  # unknown degrades


def test_get_default_model_is_provider_aware(monkeypatch):
    import ziro.core.config as config

    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    assert config.get_default_model("openrouter") == "google/gemini-2.5-flash-lite"
    assert config.get_default_model("anthropic") == "claude-sonnet-5"
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-opus-4-8")
    assert config.get_default_model("anthropic") == "claude-opus-4-8"
    # no-arg follows the default provider
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "anthropic")
    assert config.get_default_model() == "claude-opus-4-8"


def test_reasoning_effort_ziro_wins_openrouter_fallback(monkeypatch):
    import ziro.core.config as config

    monkeypatch.delenv("ZIRO_REASONING_EFFORT", raising=False)
    monkeypatch.setenv("OPENROUTER_REASONING_EFFORT", "low")
    assert config.get_reasoning_effort_default() == "low"  # legacy fallback
    monkeypatch.setenv("ZIRO_REASONING_EFFORT", "high")
    assert config.get_reasoning_effort_default() == "high"  # new name wins


def test_retry_config_ziro_wins_openrouter_fallback(monkeypatch):
    import ziro.core.config as config

    monkeypatch.setenv("OPENROUTER_MAX_RETRIES", "7")
    assert config.load_retry_config().max_attempts == 7  # legacy fallback
    monkeypatch.setenv("ZIRO_MAX_RETRIES", "2")
    assert config.load_retry_config().max_attempts == 2  # new name wins
```

- [ ] **Step 2: Run to verify it fails**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_config.py::test_get_default_provider_env_and_fallback -v`
Expected: FAIL (`AttributeError: module 'ziro.core.config' has no attribute 'get_default_provider'`).

- [ ] **Step 3: Implement**

In `packages/ziro-core/src/ziro/core/config.py`:

(a) Near the top constants (after `OPENROUTER_MODEL = …`), add:

```python
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "")
# Bootstrap fallbacks only — the live catalog is authoritative; the wizard writes
# the real <PROVIDER>_MODEL once the user picks.
PROVIDER_DEFAULT_MODEL: dict[str, str] = {
    "openrouter": "google/gemini-2.5-flash-lite",
    "anthropic": "claude-sonnet-5",
}
```

(b) Add the resolver functions (near `get_default_model`):

```python
def get_default_provider() -> str:
    """The global default provider for agents that don't pin their own."""
    from ziro.state.env_store import default_provider

    return default_provider()


def provider_api_key(provider: str) -> str:
    """The current API key for ``provider`` (re-read from env at call time)."""
    from ziro.state.env_store import PROVIDER_ENV

    entry = PROVIDER_ENV.get(provider, PROVIDER_ENV["openrouter"])
    return os.getenv(entry["key"], "")
```

(c) Replace `get_default_model`:

```python
def get_default_model(provider: str | None = None) -> str:
    """The CURRENT default model for ``provider`` (default: the global default
    provider) — re-read from os.environ so an in-session change takes effect."""
    from ziro.state.env_store import PROVIDER_ENV

    prov = provider or get_default_provider()
    entry = PROVIDER_ENV.get(prov, PROVIDER_ENV["openrouter"])
    fallback = PROVIDER_DEFAULT_MODEL.get(prov, PROVIDER_DEFAULT_MODEL["openrouter"])
    return os.getenv(entry["model"], fallback)
```

(d) Replace `get_reasoning_effort_default`:

```python
def get_reasoning_effort_default() -> str:
    # ZIRO_* (generic) wins; OPENROUTER_* kept as a back-compat fallback.
    return os.getenv(
        "ZIRO_REASONING_EFFORT",
        os.getenv("OPENROUTER_REASONING_EFFORT", OPENROUTER_REASONING_EFFORT),
    )
```

(e) In `load_retry_config`, replace the two `setdefault` lines:

```python
    data.setdefault(
        "max_attempts",
        int(os.getenv("ZIRO_MAX_RETRIES", os.getenv("OPENROUTER_MAX_RETRIES", "3"))),
    )
    data.setdefault(
        "base_delay",
        float(os.getenv("ZIRO_RETRY_BASE_DELAY", os.getenv("OPENROUTER_RETRY_BASE_DELAY", "1.0"))),
    )
```

(f) In `get_llm`, the `OPENROUTER_REASONING_EFFORT` module constant is still read for the env default. Change the effort fallback in `get_llm` (currently `else OPENROUTER_REASONING_EFFORT`) to use the getter:

```python
    effort = (
        reasoning_effort if reasoning_effort is not None
        else get_reasoning_effort_default()
    )
```

(g) Replace `get_agent_llm` body to resolve the global default provider + model:

```python
    from ziro.compaction.window import resolve_output_budget

    provider = profile.provider or get_default_provider()
    model = profile.model or get_default_model(provider)
    cfg = profile.load_compaction_config()
    max_out = resolve_output_budget(model, cfg, provider)
    effort = (
        reasoning_effort if reasoning_effort is not None
        else getattr(profile, "reasoning_effort", None)
    )
    return get_llm(
        model,
        max_tokens=max_out,
        reasoning_effort=effort,
        retry_cfg=profile.load_retry_config(),
        provider=provider,
    )
```

- [ ] **Step 4: Run to verify it passes**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_config.py -v`
Expected: PASS (all — existing + 4 new).

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/core/config.py tests/test_config.py
git commit -m "feat(config): global default provider + provider-aware model; ZIRO_* env renames"
```

---

### Task 3: `available_providers()` in the registry

**Files:**
- Modify: `packages/ziro-core/src/ziro/llm/registry.py`
- Test: `tests/test_llm_factory.py` (extend)

**Interfaces:**
- Produces: `available_providers() -> list[str]` — sorted names of registered, non-stub providers.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_llm_factory.py`:

```python
def test_available_providers_lists_registered_non_stub():
    from ziro.llm.registry import available_providers

    provs = available_providers()
    assert "openrouter" in provs
    assert provs == sorted(provs)  # sorted
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_llm_factory.py::test_available_providers_lists_registered_non_stub -v`
Expected: FAIL (`ImportError: cannot import name 'available_providers'`).

- [ ] **Step 3: Implement**

In `packages/ziro-core/src/ziro/llm/registry.py`, add after `get_provider`:

```python
def available_providers() -> list[str]:
    """Sorted names of registered, non-stub providers (for the provider picker).
    Torch-free — reads _PROVIDERS, never builds an adapter."""
    return sorted(name for name, spec in _PROVIDERS.items() if not spec.stub)
```

- [ ] **Step 4: Run to verify it passes**

Run: `uv run pytest tests/test_llm_factory.py::test_available_providers_lists_registered_non_stub -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/registry.py tests/test_llm_factory.py
git commit -m "feat(llm): registry.available_providers() for the provider picker"
```

---

### Task 4: Wire the Anthropic catalog (live `/v1/models`)

**Files:**
- Modify: `packages/ziro-core/src/ziro/llm/providers/anthropic/catalog.py`
- Test: `tests/test_anthropic_catalog.py` (create)

**Interfaces:**
- Produces: module-level `list_model_ids() -> list[str]`, `reset_cache() -> None`; `AnthropicCapabilities.list_models()` delegates to `list_model_ids()`. `context_length`/`max_completion_tokens` from `_FALLBACK`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_anthropic_catalog.py`:

```python
"""Anthropic catalog — live /v1/models fetch + fallback."""

from __future__ import annotations

import pytest

from ziro.llm.providers.anthropic import catalog as cat


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(cat, "_MODELS", None)


def test_list_model_ids_parses_live_response(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")

    class _Resp:
        def raise_for_status(self): pass
        def json(self): return {"data": [{"id": "claude-sonnet-5"}, {"id": "claude-opus-4-8"}]}

    monkeypatch.setattr(cat, "_read_disk", lambda: None)
    monkeypatch.setattr(cat, "_write_disk", lambda m: None)
    monkeypatch.setattr("httpx.get", lambda *a, **k: _Resp())
    assert cat.list_model_ids() == ["claude-opus-4-8", "claude-sonnet-5"]


def test_list_model_ids_no_key_falls_back(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(cat, "_read_disk", lambda: None)
    ids = cat.list_model_ids()
    assert "claude-sonnet-5" in ids  # documented fallback keys


def test_capabilities_delegate():
    caps = cat.AnthropicCapabilities()
    assert caps.context_length("claude-sonnet-5") == 200_000
    assert caps.max_completion_tokens("claude-sonnet-5") == 64_000
    assert caps.supports_multimodal("claude-sonnet-5") is True
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_anthropic_catalog.py -v`
Expected: FAIL (`AttributeError: module '…anthropic.catalog' has no attribute '_MODELS'`).

- [ ] **Step 3: Implement**

Overwrite `packages/ziro-core/src/ziro/llm/providers/anthropic/catalog.py`:

```python
"""Anthropic capability source — live model list (/v1/models) + a documented
fallback for the two capabilities the API does not expose (context / max-output)."""

from __future__ import annotations

import json
import os
import time

from ziro.core.paths import resolve_user_data_dir

# Documented FALLBACK — context/max are NOT in Anthropic's /v1/models response.
# model id → (context_length, max_output_tokens). Update from published docs.
_FALLBACK: dict[str, tuple[int, int]] = {
    "claude-opus-4-8": (200_000, 32_000),
    "claude-sonnet-5": (200_000, 64_000),
    "claude-haiku-4-5": (200_000, 32_000),
}

_CACHE_PATH = resolve_user_data_dir() / "anthropic_model_catalog.json"
_CACHE_TTL_S = 24 * 3600
_MODELS: list[str] | None = None  # process cache; None = not yet loaded


def _fetch_models() -> list[str]:
    """Fetch the live model id list from Anthropic (needs a key). Network-guarded."""
    try:
        import httpx

        key = os.getenv("ANTHROPIC_API_KEY", "")
        if not key:
            return []
        resp = httpx.get(
            "https://api.anthropic.com/v1/models",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
            timeout=5.0,
        )
        resp.raise_for_status()
        return [
            m["id"] for m in resp.json().get("data", [])
            if isinstance(m, dict) and isinstance(m.get("id"), str)
        ]
    except Exception:  # noqa: BLE001 — a catalog read must never crash a build/turn
        return []


def _read_disk() -> list[str] | None:
    try:
        if (time.time() - os.path.getmtime(_CACHE_PATH)) > _CACHE_TTL_S:
            return None
        return json.loads(_CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _write_disk(models: list[str]) -> None:
    try:
        _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _CACHE_PATH.write_text(json.dumps(models), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def list_model_ids() -> list[str]:
    """Sorted Anthropic model ids — disk-cached (24h), live fetch on miss, and the
    documented fallback keys when offline / no key."""
    global _MODELS
    if _MODELS is None:
        disk = _read_disk()
        if disk is not None:
            _MODELS = disk
        else:
            _MODELS = _fetch_models()
            if _MODELS:
                _write_disk(_MODELS)
    return sorted(_MODELS) if _MODELS else sorted(_FALLBACK)


def reset_cache() -> None:
    global _MODELS
    _MODELS = None


class AnthropicCapabilities:
    """Implements ``ziro.llm.models.CapabilitySource`` — live model list + a
    documented fallback for the two capabilities the API doesn't expose."""

    def list_models(self) -> list[str]:
        return list_model_ids()

    def context_length(self, model: str) -> int | None:
        row = _FALLBACK.get(model)
        return row[0] if row else None

    def max_completion_tokens(self, model: str) -> int | None:
        row = _FALLBACK.get(model)
        return row[1] if row else None

    def supports_parameter(self, model: str, parameter: str) -> bool | None:
        # Anthropic always needs max_tokens and supports thinking (reasoning).
        if parameter in ("max_tokens", "reasoning"):
            return True
        return None

    def supports_multimodal(self, model: str) -> bool | None:
        return True
```

- [ ] **Step 4: Run to verify it passes**

Run: `uv run pytest tests/test_anthropic_catalog.py -v`
Expected: PASS (3 passed).

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/providers/anthropic/catalog.py tests/test_anthropic_catalog.py
git commit -m "feat(anthropic): wire live /v1/models catalog with disk cache + fallback"
```

---

### Task 5: Wire the Anthropic adapter (`ChatAnthropic`)

**Files:**
- Modify: `packages/ziro-core/pyproject.toml` (add dep), `packages/ziro-core/src/ziro/llm/providers/anthropic/adapter.py`
- Test: `tests/test_anthropic_adapter.py` (create)

**Interfaces:**
- Consumes: `Connection`, `GenParams`, `AnthropicCapabilities` (Task 4).
- Produces: `AnthropicAdapter.build(*, model, connection, params, retry_cfg=None) -> AnthropicAdapter`; full `LLMAdapter` surface.

- [ ] **Step 1: Add the dependency**

Run: `cd packages/ziro-core && uv add langchain-anthropic && cd -`
Expected: `langchain-anthropic` added to `pyproject.toml` + `uv.lock`; `python -c "import langchain_anthropic"` works.

- [ ] **Step 2: Write the failing test**

Create `tests/test_anthropic_adapter.py`:

```python
"""AnthropicAdapter over a faked ChatAnthropic."""

from __future__ import annotations

import langchain_anthropic
import pytest
from langchain_core.messages import AIMessage

from ziro.core.retry import RetryConfig
from ziro.llm.models import Connection, GenParams


class _FakeChatAnthropic:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.model = kwargs.get("model")

    def invoke(self, messages, config=None, **kw):
        return AIMessage(content="hi")

    def bind_tools(self, tools):
        return self


@pytest.fixture(autouse=True)
def _fake(monkeypatch):
    monkeypatch.setattr(langchain_anthropic, "ChatAnthropic", _FakeChatAnthropic)


def _build(**params):
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter

    return AnthropicAdapter.build(
        model="claude-sonnet-5",
        connection=Connection(api_key="sk-ant"),
        params=GenParams(**params),
        retry_cfg=RetryConfig(enabled=False),
    )


def test_build_returns_adapter_and_forces_max_tokens():
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter

    adapter = _build()  # no max_tokens → catalog fallback (64000) for sonnet-5
    assert isinstance(adapter, AnthropicAdapter)
    assert adapter.chat_client.kwargs["max_tokens"] == 64_000


def test_reasoning_effort_maps_to_thinking_and_drops_temperature():
    adapter = _build(reasoning_effort="high", temperature=0.7, max_tokens=1000)
    kw = adapter.chat_client.kwargs
    assert kw["thinking"] == {"type": "enabled", "budget_tokens": 16384}
    assert kw["max_tokens"] > 16384          # bumped above the budget
    assert "temperature" not in kw           # dropped when thinking is on


def test_temperature_passes_when_no_thinking():
    adapter = _build(temperature=0.3, max_tokens=500)
    assert adapter.chat_client.kwargs["temperature"] == 0.3


def test_invoke_forwards():
    adapter = _build()
    assert adapter.invoke("hello").content == "hi"
```

- [ ] **Step 3: Run to verify it fails**

Run: `uv run pytest tests/test_anthropic_adapter.py -v`
Expected: FAIL (`NotImplementedError: anthropic adapter is a scaffold …`).

- [ ] **Step 4: Implement**

Overwrite `packages/ziro-core/src/ziro/llm/providers/anthropic/adapter.py`:

```python
"""AnthropicAdapter: the LLMAdapter backed by langchain-anthropic's ChatAnthropic.

Mirrors OpenrouterAdapter (retry applied once at construction / re-applied on
bind_tools). ``ChatAnthropic`` is imported function-locally in ``build()`` so the
SDK loads only when a turn builds an adapter — reads of the registry / catalog
stay torch-free."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, BaseMessageChunk
from langchain_core.runnables import Runnable, RunnableConfig
from langchain_core.tools import BaseTool
from pydantic import SecretStr

from ziro.core.retry import RetryConfig, apply_retry
from ziro.llm.adapter import LLMAdapter
from ziro.llm.models import Connection, GenParams
from ziro.llm.providers.anthropic.catalog import AnthropicCapabilities

_CAPS = AnthropicCapabilities()
_THINKING_BUDGET = {"low": 1024, "medium": 4096, "high": 16384}


class AnthropicAdapter(LLMAdapter):
    def __init__(self, chat_client, retry_cfg: RetryConfig | None = None):
        self._chat_client = chat_client
        self._retry_cfg = retry_cfg or RetryConfig()
        self._runnable: Runnable = apply_retry(chat_client, self._retry_cfg)

    @classmethod
    def build(
        cls, *, model: str, connection: Connection, params: GenParams,
        retry_cfg: RetryConfig | None = None,
    ) -> "AnthropicAdapter":
        from langchain_anthropic import ChatAnthropic

        # Anthropic REQUIRES max_tokens.
        max_tokens = params.max_tokens or _CAPS.max_completion_tokens(model) or 4096
        kwargs: dict = {}
        effort = (params.reasoning_effort or "").strip().lower()
        if effort in _THINKING_BUDGET:
            budget = _THINKING_BUDGET[effort]
            if max_tokens <= budget:
                max_tokens = budget + 1024  # Anthropic requires max_tokens > budget
            kwargs["thinking"] = {"type": "enabled", "budget_tokens": budget}
        elif params.temperature is not None:
            # temperature is disallowed together with thinking, so only when off.
            kwargs["temperature"] = params.temperature

        chat_client = ChatAnthropic(
            model=model,
            api_key=SecretStr(connection.api_key),
            max_tokens=max_tokens,
            **kwargs,
        )
        return cls(chat_client, retry_cfg)

    @property
    def model(self) -> str:
        return self._chat_client.model

    @property
    def chat_client(self):
        """Escape hatch to the raw, un-retried client — for introspection/tests."""
        return self._chat_client

    @property
    def runnable(self) -> Runnable:
        return self._runnable

    def invoke(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> BaseMessage:
        return self._runnable.invoke(messages, config)

    async def ainvoke(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> BaseMessage:
        return await self._runnable.ainvoke(messages, config)

    def stream(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> Iterator[BaseMessageChunk]:
        yield from self._runnable.stream(messages, config)

    async def astream(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> AsyncIterator[BaseMessageChunk]:
        async for chunk in self._runnable.astream(messages, config):
            yield chunk

    def bind_tools(self, tools: list[BaseTool]) -> "AnthropicAdapter":
        bound = self._chat_client.bind_tools(tools)
        new = AnthropicAdapter.__new__(AnthropicAdapter)
        new._chat_client = self._chat_client
        new._retry_cfg = self._retry_cfg
        new._runnable = apply_retry(bound, self._retry_cfg)
        return new

    def context_window(self) -> int | None:
        return _CAPS.context_length(self.model)

    def max_output_tokens(self) -> int | None:
        return _CAPS.max_completion_tokens(self.model)

    def supports(self, parameter: str) -> bool | None:
        return _CAPS.supports_parameter(self.model, parameter)
```

- [ ] **Step 5: Run to verify it passes**

Run: `uv run pytest tests/test_anthropic_adapter.py -v`
Expected: PASS (4 passed).

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/pyproject.toml packages/ziro-core/uv.lock \
        packages/ziro-core/src/ziro/llm/providers/anthropic/adapter.py \
        tests/test_anthropic_adapter.py
git commit -m "feat(anthropic): wire AnthropicAdapter over langchain_anthropic.ChatAnthropic"
```

---

### Task 6: Register the Anthropic provider

**Files:**
- Modify: `packages/ziro-core/src/ziro/llm/providers/anthropic/__init__.py`, `packages/ziro-core/src/ziro/llm/registry.py`
- Test: `tests/test_llm_factory.py`, `tests/test_anthropic_scaffold.py`, `tests/test_instant_tui.py` (update)

**Interfaces:**
- Consumes: `available_providers` (Task 3), `AnthropicAdapter` (Task 5), `AnthropicCapabilities` (Task 4).
- Produces: `anthropic` in `_PROVIDERS` (non-stub, selectable); `build_adapter("anthropic", …)` works.

- [ ] **Step 1: Update the tests to the registered state**

In `tests/test_llm_factory.py`, replace `test_available_providers_lists_registered_non_stub` and update the anthropic-not-registered test:

```python
def test_available_providers_lists_registered_non_stub():
    from ziro.llm.registry import available_providers

    assert available_providers() == ["anthropic", "openrouter"]


def test_build_adapter_anthropic(monkeypatch):
    import langchain_anthropic
    from tests.test_anthropic_adapter import _FakeChatAnthropic
    from ziro.llm.connection import OpenRouterConnection  # noqa: F401 (fixture context)
    from ziro.llm.registry import build_adapter
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter

    monkeypatch.setattr(langchain_anthropic, "ChatAnthropic", _FakeChatAnthropic)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    adapter = build_adapter("anthropic", model="claude-sonnet-5")
    assert isinstance(adapter, AnthropicAdapter)
```

Delete the old `test_anthropic_is_not_registered` (anthropic is now registered). In `tests/test_anthropic_scaffold.py`, delete `test_scaffold_is_not_registered` and change `PROVIDER.stub is True` → `PROVIDER.stub is False` in `test_scaffold_modules_import`.

In `tests/test_instant_tui.py`, extend the torch-free guard to also resolve anthropic:

```python
    code = (
        "import sys\n"
        "from ziro.llm.registry import get_provider\n"
        "get_provider('openrouter'); get_provider('anthropic')\n"
        "sys.exit(1 if 'torch' in sys.modules else 0)"
    )
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest tests/test_llm_factory.py::test_available_providers_lists_registered_non_stub -v`
Expected: FAIL (returns `["openrouter"]` — anthropic not yet registered).

- [ ] **Step 3: Implement**

In `packages/ziro-core/src/ziro/llm/providers/anthropic/__init__.py`, change `stub=True` → `stub=False`.

In `packages/ziro-core/src/ziro/llm/registry.py`, uncomment the two anthropic lines:

```python
from ziro.llm.providers import anthropic, openrouter
```
and
```python
    "anthropic": anthropic.PROVIDER,
```

- [ ] **Step 4: Run to verify they pass**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_llm_factory.py tests/test_anthropic_scaffold.py tests/test_instant_tui.py -v`
Expected: PASS (all).

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/providers/anthropic/__init__.py \
        packages/ziro-core/src/ziro/llm/registry.py \
        tests/test_llm_factory.py tests/test_anthropic_scaffold.py tests/test_instant_tui.py
git commit -m "feat(llm): register the anthropic provider (stub=False, _PROVIDERS)"
```

---

### Task 7: Provider-aware key validation (`check_provider_key`)

**Files:**
- Modify: `app/onboarding/validate.py`
- Test: `tests/test_onboarding_validate.py` (create)

**Interfaces:**
- Produces: `check_provider_key(provider: str, key: str, *, transport=None) -> str` (`"ok"|"invalid"|"network"`). `check_openrouter_key` kept as a thin wrapper.

- [ ] **Step 1: Write the failing test**

Create `tests/test_onboarding_validate.py`:

```python
"""Provider-aware key validation."""

from __future__ import annotations

import httpx
import pytest

from app.onboarding.validate import check_provider_key


def _transport(status: int) -> httpx.MockTransport:
    return httpx.MockTransport(lambda req: httpx.Response(status))


@pytest.mark.parametrize("provider,url_host", [
    ("openrouter", "openrouter.ai"),
    ("anthropic", "api.anthropic.com"),
])
async def test_ok_and_invalid(provider, url_host):
    assert await check_provider_key(provider, "k", transport=_transport(200)) == "ok"
    assert await check_provider_key(provider, "k", transport=_transport(401)) == "invalid"


async def test_network_failure_is_network():
    def _boom(req):
        raise httpx.ConnectError("down")
    t = httpx.MockTransport(_boom)
    assert await check_provider_key("anthropic", "k", transport=t) == "network"
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_onboarding_validate.py -v`
Expected: FAIL (`ImportError: cannot import name 'check_provider_key'`).

- [ ] **Step 3: Implement**

Overwrite `app/onboarding/validate.py`:

```python
"""F28 — live provider key check for the wizard/settings forms."""
from __future__ import annotations

import httpx

# provider → (url, header-builder). A 2xx = ok, any other HTTP status = invalid,
# a transport failure = network (the caller offers save-anyway).
_CHECK = {
    "openrouter": (
        "https://openrouter.ai/api/v1/key",
        lambda key: {"Authorization": f"Bearer {key}"},
    ),
    "anthropic": (
        "https://api.anthropic.com/v1/models",
        lambda key: {"x-api-key": key, "anthropic-version": "2023-06-01"},
    ),
}


async def check_provider_key(
    provider: str, key: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> str:
    """``ok`` (2xx) | ``invalid`` (HTTP error status) | ``network`` (transport fail)."""
    url, headers = _CHECK.get(provider, _CHECK["openrouter"])
    try:
        async with httpx.AsyncClient(transport=transport, timeout=8.0) as client:
            r = await client.get(url, headers=headers(key))
    except httpx.HTTPError:
        return "network"
    return "ok" if r.is_success else "invalid"


async def check_openrouter_key(
    key: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> str:
    """Back-compat wrapper for the OpenRouter-specific check."""
    return await check_provider_key("openrouter", key, transport=transport)
```

- [ ] **Step 4: Run to verify it passes**

Run: `uv run pytest tests/test_onboarding_validate.py -v`
Expected: PASS (3 passed).

- [ ] **Step 5: Commit**

```bash
git add app/onboarding/validate.py tests/test_onboarding_validate.py
git commit -m "feat(onboarding): provider-aware check_provider_key (openrouter + anthropic)"
```

---

### Task 8: Provider-first wizard + `/settings` provider row (TUI)

**Files:**
- Modify: `app/tui/screens/wizard.py`
- Test: `tests/test_onboarding_screens.py` (extend)

**Interfaces:**
- Consumes: `registry.available_providers` (Task 3), `env_store.PROVIDER_ENV`, `config.get_default_provider` (Task 2), `check_provider_key` (Task 7), `capabilities.list_models` (existing).
- Produces: `WizardScreen` with a `provider` section; `SettingsScreen` provider row.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_onboarding_screens.py` (the file's autouse `_offline_model_catalog` fixture already stubs `_load_model_ids`; add a `check_provider_key` stub inline):

```python
async def test_wizard_provider_section_persists_and_leads(iso, monkeypatch):
    """The provider section is first, persists ZIRO_LLM_PROVIDER, and the key
    section then targets that provider's key env."""
    from app.onboarding import env_store
    from app.tui.screens import wizard as wz

    async def _ok(provider, key, *, transport=None):
        return "ok"
    monkeypatch.setattr(wz, "check_provider_key", _ok)

    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        assert app.screen._section() == "provider"
        # pick "anthropic" (down to it, enter). available_providers() is sorted →
        # ["anthropic", "openrouter"], so anthropic is the FIRST option.
        await pilot.press("enter")             # select anthropic
        await pilot.pause()
        assert app.screen._section() == "key"
        assert app.screen._provider == "anthropic"
    assert env_store.read_env_file()["ZIRO_LLM_PROVIDER"] == "anthropic"
```

- [ ] **Step 2: Run to verify it fails**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_onboarding_screens.py::test_wizard_provider_section_persists_and_leads -v`
Expected: FAIL (`_section()` is `"key"`, not `"provider"`).

- [ ] **Step 3: Implement**

In `app/tui/screens/wizard.py`:

(a) Add `"provider"` to `WIZARD_SECTIONS` and a title:

```python
WIZARD_SECTIONS: tuple[str, ...] = ("provider", "key", "model", "theme", "advanced")
```
```python
_TITLES = {
    "provider": "LLM provider  ·  Esc to skip",
    "key": "API key  ·  required",
    "model": "Default model  ·  Esc to skip",
    "theme": "Theme  ·  Esc to skip",
    "advanced": "Langfuse & database  ·  Esc to skip",
}
```

(b) In `__init__`, initialise `self._provider`:

```python
        from ziro.core.config import get_default_provider

        self._provider = get_default_provider()
```
(This is a function-local import inside `__init__` — acceptable; the module stays config-free at import.)

(c) Change `_load_model_ids` to be provider-aware:

```python
def _load_model_ids(provider: str) -> list[str]:
    """The live model list for ``provider`` (disk-cached, torch-free)."""
    try:
        from ziro.llm.capabilities import list_models

        return list_models(provider)
    except Exception:  # noqa: BLE001 — a catalog read must never block setup
        return []
```

(d) In `_show_section`, add the `provider` branch (before `key`) and make `key`/`model` provider-aware. Replace the `if sec == "key":` block's start and add a `provider` branch:

```python
        if sec == "provider":
            from ziro.llm.registry import available_providers

            names = available_providers()
            ol = OptionList(*[Option(p, id=p) for p in names], id="wizard-provider-list")
            body.mount(Static("Choose your LLM provider (Esc keeps the current default):"))
            body.mount(ol)
            # highlight the current default
            if self._provider in names:
                ol.highlighted = names.index(self._provider)
            ol.focus()
        elif sec == "key":
            from ziro.state.env_store import PROVIDER_ENV

            key_env = PROVIDER_ENV[self._provider]["key"]
            current = read_env_file().get(key_env, "")
            hint = (
                f"{self._provider} key — current: ····{current[-4:]}  (Enter keeps it)"
                if current
                else f"{self._provider} API key — pasted input is hidden."
            )
            body.mount(Static(hint))
            body.mount(Input(password=True, placeholder="sk-…", id="wizard-key-input"))
```

Change the `model` branch to pass the provider + persist to the right env:

```python
        elif sec == "model":
            self._all_models = _load_model_ids(self._provider)
            hint = (
                "Type to filter the live model list, pick one, or type a custom id — Enter:"
                if self._all_models
                else "Catalog unavailable — type a model id (Enter), or Esc to skip:"
            )
            body.mount(Static(hint))
            body.mount(Input(placeholder="filter or custom model id", id="wizard-model-input"))
            body.mount(OptionList(id="wizard-model-list", markup=False))
            self._refresh_model_options("")
            self.query_one("#wizard-model-input", Input).focus()
```

(e) Add the provider-list selection handler + persist. In `on_option_list_option_selected`, add a `provider` branch and update the `model`/`theme` branches' persistence:

```python
    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self._esc_quit_armed = False
        sec = self._section()
        if sec == "provider" and event.option_list.id == "wizard-provider-list":
            self._provider = str(event.option.id)
            persist_env({"ZIRO_LLM_PROVIDER": self._provider})
            self.sections_changed.add("provider")
            self._advance()
        elif sec == "model" and event.option_list.id == "wizard-model-list":
            from ziro.state.env_store import PROVIDER_ENV

            persist_env({PROVIDER_ENV[self._provider]["model"]: str(event.option.id)})
            self.sections_changed.add("model")
            self._advance()
        elif sec == "theme" and event.option_list.id == "wizard-theme-list":
            from ziro.core.ui_prefs import set_theme_pref

            set_theme_pref(str(event.option.id))
            self.sections_changed.add("theme")
            self._advance()
```

(f) Update the key + model input submit handlers to persist to the provider's env + validate the provider's key. Replace the `on_input_submitted` model branch and the `_validate_key` call site + `_validate_key` body's persist:

```python
        elif event.input.id == "wizard-model-input" and sec == "model":
            from ziro.state.env_store import PROVIDER_ENV

            model = event.value.strip()
            if model:
                persist_env({PROVIDER_ENV[self._provider]["model"]: model})
                self.sections_changed.add("model")
            self._advance()
```

In the key submit path (the `if event.input.id == "wizard-key-input":` branch), the "keep existing key" check reads the provider's key env:

```python
        if event.input.id == "wizard-key-input":
            from ziro.state.env_store import PROVIDER_ENV

            key = event.value.strip()
            saved = read_env_file().get(PROVIDER_ENV[self._provider]["key"], "")
            if not key and saved:
                self._advance()
                return
            if not key:
                self.query_one("#wizard-status", Static).update("Paste a key first.")
                return
            self._validate_key(key)
```

In `_validate_key`, validate + persist against the provider:

```python
    @work(exclusive=True)
    async def _validate_key(self, key: str) -> None:
        from ziro.state.env_store import PROVIDER_ENV

        status = self.query_one("#wizard-status", Static)
        status.update("validating…")
        verdict = await check_provider_key(self._provider, key)
        if verdict == "ok" or (verdict == "network" and self._network_soft_fail):
            persist_env({PROVIDER_ENV[self._provider]["key"]: key})
            self._key_saved = True
            self.sections_changed.add("key")
            note = " (saved unverified — network unreachable)" if verdict != "ok" else ""
            status.update(f"key saved{note}")
            self._advance()
        elif verdict == "network":
            self._network_soft_fail = True
            status.update("Could not reach the provider — press Enter again to save anyway.")
        else:
            status.update("That key looks invalid — check it and retry.")
```

Change the import at the top of the file: `from app.onboarding.validate import check_openrouter_key` → `from app.onboarding.validate import check_provider_key`. Update `self._key_saved` init in `__init__` to be provider-aware:

```python
        from ziro.state.env_store import PROVIDER_ENV

        self._key_saved = bool(read_env_file().get(PROVIDER_ENV[self._provider]["key"]))
```
(Place this AFTER `self._provider` is set.)

(g) Add the `provider` row to `SettingsScreen`:

```python
_SETTINGS_ROWS = [
    ("provider", "LLM provider — default provider + its key + model"),
    ("key", "API key — the default provider's credential (validated)"),
    ("model", "Default model — for the default provider"),
    ("theme", "Theme — live preview + persisted"),
    ("advanced", "Langfuse & database — DATABASE_URL applies next launch"),
]
```

In `SettingsScreen.on_option_list_option_selected`, the `provider` row opens the full provider sub-flow:

```python
    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        section = str(event.option.id)
        sections = ("provider", "key", "model") if section == "provider" else (section,)
        screen = WizardScreen(sections=sections)

        def _done(_ok: bool | str | None) -> None:
            if screen.sections_changed:
                self._edited = section

        self.app.push_screen(screen, _done)
```

- [ ] **Step 4: Run to verify it passes**

Run: `OPENROUTER_API_KEY=sk-test uv run pytest tests/test_onboarding_screens.py -v`
Expected: PASS (all — existing + new). If a pre-existing wizard test asserted the first section was `"key"`, update its assertion to `"provider"` (the section order changed by design).

- [ ] **Step 5: Commit**

```bash
git add app/tui/screens/wizard.py tests/test_onboarding_screens.py
git commit -m "feat(wizard): provider-first flow + provider-aware key/model + settings provider row"
```

---

### Task 9: Console parity (`prompts.py`)

**Files:**
- Modify: `app/onboarding/prompts.py`
- Test: `tests/test_onboarding_prompts.py` (extend if present, else create)

**Interfaces:**
- Consumes: `available_providers`, `PROVIDER_ENV`, `get_default_provider`, `check_provider_key`, `list_models`.
- Produces: `_wizard_console` prompts provider → key → model, provider-aware.

- [ ] **Step 1: Write the failing test**

Create/append `tests/test_onboarding_prompts.py`:

```python
"""Console wizard parity: provider prompt + provider-aware persistence."""

from __future__ import annotations


def test_wizard_console_persists_provider_key_model(iso, monkeypatch):
    from app.onboarding import env_store, prompts
    from app.onboarding.flow import FlowState

    inputs = iter(["anthropic", "sk-ant", "claude-sonnet-5"])
    monkeypatch.setattr("builtins.input", lambda *a: next(inputs))
    monkeypatch.setattr(prompts.getpass, "getpass", lambda *a: next(inputs))

    async def _ok(provider, key, *, transport=None):
        return "ok"
    monkeypatch.setattr(prompts, "check_provider_key", _ok)
    monkeypatch.setattr(prompts, "_load_console_models", lambda p: ["claude-sonnet-5"])

    state = FlowState(user_flag=None, agent_flag=None, thread_flag=None)
    prompts._wizard_console(state)

    env = env_store.read_env_file()
    assert env["ZIRO_LLM_PROVIDER"] == "anthropic"
    assert env["ANTHROPIC_API_KEY"] == "sk-ant"
    assert env["ANTHROPIC_MODEL"] == "claude-sonnet-5"
```

Reuse the `iso` fixture from `tests/test_onboarding_screens.py` (import it or duplicate the `tmp_path`/`ZIRO_HOME` setup as a local fixture in this file).

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_onboarding_prompts.py::test_wizard_console_persists_provider_key_model -v`
Expected: FAIL (no provider prompt; `ZIRO_LLM_PROVIDER` not persisted).

- [ ] **Step 3: Implement**

In `app/onboarding/prompts.py`, change the import and rewrite `_wizard_console` to prompt provider → key → model. Add a small console model-list helper:

```python
from app.onboarding.validate import check_provider_key


def _load_console_models(provider: str) -> list[str]:
    try:
        from ziro.llm.capabilities import list_models
        return list_models(provider)
    except Exception:  # noqa: BLE001
        return []


def _wizard_console(state: FlowState) -> bool:
    """Console wizard: provider → key → model (parity with WizardScreen)."""
    import asyncio
    import getpass

    from ziro.core.config import get_default_provider
    from ziro.state.env_store import PROVIDER_ENV, persist_env, read_env_file
    from ziro.llm.registry import available_providers

    provs = available_providers()
    default = get_default_provider()
    raw = input(f"LLM provider {provs} [Enter keeps {default}]: ").strip().lower()
    provider = raw if raw in provs else default
    persist_env({"ZIRO_LLM_PROVIDER": provider})

    key_env = PROVIDER_ENV[provider]["key"]
    while True:
        current = read_env_file().get(key_env, "")
        prompt = (
            f"{provider} API key (Enter keeps ····{current[-4:]}): " if current
            else f"{provider} API key (input hidden): "
        )
        key = getpass.getpass(prompt).strip()
        if not key:
            if current:
                state.key_present = True
                break
            print("The API key is required.")
            continue
        verdict = asyncio.run(check_provider_key(provider, key))
        if verdict in ("ok", "network"):
            persist_env({key_env: key})
            state.key_present = True
            break
        print("That key looks invalid — check it and try again.")

    model_env = PROVIDER_ENV[provider]["model"]
    models = _load_console_models(provider)
    hint = f" e.g. {models[0]}" if models else ""
    model = input(f"Default model for {provider}{hint} [Enter skips]: ").strip()
    if model:
        persist_env({model_env: model})
    state.key_present = True
    return True
```

(Keep `getpass` importable at module level if the test patches `prompts.getpass.getpass` — add `import getpass` at module top if not already there.)

- [ ] **Step 4: Run to verify it passes**

Run: `uv run pytest tests/test_onboarding_prompts.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/onboarding/prompts.py tests/test_onboarding_prompts.py
git commit -m "feat(onboarding): console wizard parity — provider prompt + provider-aware key/model"
```

---

### Task 10: `.env.example`, docs, full verification

**Files:**
- Modify: `.env.example`, `CLAUDE.md`

- [ ] **Step 1: Rewrite `.env.example`**

Overwrite `.env.example`:

```dotenv
# ── LLM provider ──────────────────────────────────────────────
# Default provider for agents that don't pin their own (meta.yaml provider:)
ZIRO_LLM_PROVIDER=openrouter          # openrouter | anthropic

# Cross-provider knobs (apply to whichever provider is active)
ZIRO_REASONING_EFFORT=                # low | medium | high  (empty = off)
# ZIRO_MAX_RETRIES=3
# ZIRO_RETRY_BASE_DELAY=1.0

# ── OpenRouter (https://openrouter.ai) ────────────────────────
OPENROUTER_API_KEY=
OPENROUTER_MODEL=google/gemini-2.5-flash-lite
# App identity shown on OpenRouter activity/rankings (HTTP-Referer + X-OpenRouter-Title)
OPENROUTER_APP_TITLE=Ziro
OPENROUTER_APP_URL=https://www.langchain.com/langgraph

# ── Anthropic (https://console.anthropic.com) ─────────────────
# ANTHROPIC_API_KEY=
# ANTHROPIC_MODEL=claude-sonnet-5

# ── Langfuse monitoring (https://langfuse.com) ────────────────
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
LANGFUSE_HOST=https://cloud.langfuse.com

# ── Production PostgreSQL — uncomment to enable prod backends ──
# Start Postgres first: docker compose up -d
# DATABASE_URL=postgresql+psycopg://agent:agent@localhost:5432/agentdb

# ── Optional: LangSmith tracing ───────────────────────────────
# LANGCHAIN_TRACING_V2=true
# LANGCHAIN_API_KEY=
```

- [ ] **Step 2: Update CLAUDE.md**

In `CLAUDE.md`, in the "### LLM Adapter & Provider Registry" section, after the `capabilities.py` bullet, add:

```markdown
- **Global default provider** — `ZIRO_LLM_PROVIDER` (default `openrouter`) is the
  provider agents without a pinned `meta.yaml provider:` fall back to;
  `config.get_default_provider()` / `get_default_model(provider)` /
  `provider_api_key(provider)` resolve it, and per-provider keys/models
  (`OPENROUTER_API_KEY`/`ANTHROPIC_API_KEY`, `OPENROUTER_MODEL`/`ANTHROPIC_MODEL`)
  are mapped in `env_store.PROVIDER_ENV`. Cross-provider knobs are `ZIRO_*`
  (`ZIRO_REASONING_EFFORT`/`ZIRO_MAX_RETRIES`/`ZIRO_RETRY_BASE_DELAY`, each with an
  `OPENROUTER_*` back-compat fallback). **`anthropic` is now a live provider**
  (`langchain_anthropic.ChatAnthropic`; live `/v1/models`; `max_tokens` forced;
  reasoning→`thinking`). The provider-first wizard + `/settings` provider row +
  console renderer configure it. See
  `docs/superpowers/specs/2026-07-08-multi-provider-selection-anthropic-design.md`.
```

- [ ] **Step 3: Full verification**

Run the LLM + onboarding + config surface:
```bash
OPENROUTER_API_KEY=sk-test uv run pytest \
  tests/test_env_store_providers.py tests/test_config.py tests/test_llm_factory.py \
  tests/test_anthropic_catalog.py tests/test_anthropic_adapter.py tests/test_anthropic_scaffold.py \
  tests/test_llm_capabilities.py tests/test_onboarding_validate.py \
  tests/test_onboarding_screens.py tests/test_onboarding_prompts.py tests/test_instant_tui.py -q
```
Expected: PASS (all).

Then the whole suite:
```bash
OPENROUTER_API_KEY=sk-test uv run pytest -q
```
Expected: PASS except the known `test_launch_sync` flake (revert its `.vscode/launch.json` touch; do not commit it). Any other failure tied to this branch → STOP, do not paper over.

Then scoped mypy:
```bash
cd packages/ziro-core && uv run mypy src/ziro/llm/ src/ziro/core/config.py src/ziro/state/env_store.py
```
Expected: clean (no new errors).

Also confirm resolving providers is still torch-free:
```bash
uv run python -c "import sys; from ziro.llm.capabilities import list_models; list_models('anthropic'); print('torch:', 'torch' in sys.modules)"
```
Expected: `torch: False`.

- [ ] **Step 4: Commit**

```bash
git add .env.example CLAUDE.md
git commit -m "docs: .env.example provider sections + CLAUDE.md global default provider + anthropic"
```

---

## Self-Review

**Spec coverage** — each spec section maps to a task:
- Config layer (global default provider, env renames) → Tasks 1 (env_store) + 2 (config)
- `available_providers` → Task 3
- Anthropic catalog (live `/v1/models`) → Task 4
- Anthropic adapter (`ChatAnthropic`, max_tokens, thinking) → Task 5 (+ dep)
- Register anthropic → Task 6
- `check_provider_key` → Task 7
- Provider-first wizard + `/settings` row → Task 8
- Console parity → Task 9
- `.env.example` + CLAUDE.md + torch-free guard + verification → Tasks 6 (guard) + 10
- Env naming table → Tasks 1/2 (definitions) + 10 (`.env.example`)

**Type consistency** — `PROVIDER_ENV` shape (`{"key","model"}`) is identical in env_store (Task 1), config (Task 2), and the wizard/console (Tasks 8/9). `get_default_provider`/`get_default_model(provider)`/`provider_api_key(provider)` signatures match across config (Task 2) and callers (Tasks 8/9). `check_provider_key(provider, key, *, transport=None)` matches across validate (Task 7), wizard (Task 8), console (Task 9). `available_providers() -> list[str]` matches registry (Task 3) and callers (Tasks 6/8/9). `AnthropicAdapter.build(*, model, connection, params, retry_cfg=None)` matches the `LLMAdapter`/registry contract (Task 5).

**Placeholder scan** — no TBD/TODO; every code step is complete. The Task 8 note "update a pre-existing test asserting first section is 'key'" is a concrete instruction, not a placeholder.

**Ordering** — config foundation (1–3) → anthropic (4–6) → wizard/console (7–9) → docs/verify (10). Task 6's `test_build_adapter_anthropic` imports `_FakeChatAnthropic` from Task 5's test file (created first). Task 8's provider-first test depends on anthropic being registered (Task 6) so `available_providers()` returns two entries.
