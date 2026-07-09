# LLM Provider Registry Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restructure the LLM layer into a clean per-provider registry so a new native-SDK provider is "drop-in a folder + one registry line," with a provider-neutral capability facade decoupling compaction/attachments from OpenRouter.

**Architecture:** Each provider lives in `ziro/llm/providers/<name>/` (adapter + capability wrapper). A central `ziro/llm/registry.py` maps provider name → `ProviderSpec` and builds adapters after resolving connection from the provider's own `ConnectionResolver`. A neutral `ziro/llm/capabilities.py` facade dispatches per-model lookups by provider. The existing OpenRouter path is reshaped into this structure (behavior byte-identical); an inert `anthropic` reference scaffold proves the seam without being wired.

**Tech Stack:** Python 3.12, `langchain-openai` (`ChatOpenAI`), `pydantic` (`SecretStr`), `pytest`, `uv`, `mypy`.

## Global Constraints

- All source lives under `packages/ziro-core/src/ziro/`; tests under `tests/` at repo root.
- Import package is `ziro`; new code imports `ziro.*` (never `app.*`).
- The low-level OpenRouter client module `ziro/llm/openrouter_catalog.py` **must not be moved or renamed** — 6 test files monkeypatch its module globals (`_CATALOG`, `_CATALOG_PATH`, `_CATALOG_TTL_S`, `get_model_spec`, `list_model_ids`). It stays as-is; the provider folder *wraps* it.
- `ConnectionResolver.resolve()` reads the API key at **call time** (via `ziro.core.config.get_api_key()`), never freezing it at import — preserves the F28 in-session key-change contract asserted by `test_config.py`.
- `provider=None` everywhere means "default provider" (`"openrouter"`) → byte-identical to pre-refactor behavior.
- Unknown provider fails fast with `ValueError` — never a silent fallback.
- Test runner: `uv run pytest <path> -v`. Type check: `uv run mypy .` (from `packages/ziro-core/`, matching the existing `mypy .` command).
- Commit after every task with the shown message; work on the current branch (`feature/monorepo-restructure`).

---

## File Structure

**Create:**
- `packages/ziro-core/src/ziro/llm/models.py` — `Connection`, `GenParams`, `ConnectionResolver`, `CapabilitySource`, `ProviderSpec`
- `packages/ziro-core/src/ziro/llm/connection.py` — `OpenRouterConnection` resolver
- `packages/ziro-core/src/ziro/llm/registry.py` — `_PROVIDERS`, `get_provider`, `build_adapter`
- `packages/ziro-core/src/ziro/llm/capabilities.py` — the provider-neutral facade
- `packages/ziro-core/src/ziro/llm/providers/__init__.py`
- `packages/ziro-core/src/ziro/llm/providers/openrouter/__init__.py` — `PROVIDER` descriptor
- `packages/ziro-core/src/ziro/llm/providers/openrouter/adapter.py` — `OpenrouterAdapter` (moved)
- `packages/ziro-core/src/ziro/llm/providers/openrouter/catalog.py` — `OpenRouterCapabilities` wrapper
- `packages/ziro-core/src/ziro/llm/providers/anthropic/__init__.py` — inert `PROVIDER` (unregistered)
- `packages/ziro-core/src/ziro/llm/providers/anthropic/adapter.py` — inert skeleton
- `packages/ziro-core/src/ziro/llm/providers/anthropic/catalog.py` — static capability table
- Tests: `tests/test_llm_models.py`, `tests/test_openrouter_capabilities.py`, `tests/test_llm_connection.py`, `tests/test_llm_capabilities.py`, `tests/test_anthropic_scaffold.py`

**Modify:**
- `packages/ziro-core/src/ziro/llm/openrouter_adapter.py` → thin shim
- `packages/ziro-core/src/ziro/llm/factory.py` → thin shim (after a transitional edit)
- `packages/ziro-core/src/ziro/core/config.py` → drop connection kwargs from `build_adapter` calls
- `packages/ziro-core/src/ziro/compaction/window.py` → facade + thread `provider`
- `packages/ziro-core/src/ziro/io/attachments.py` → facade + thread `provider`
- `packages/ziro-core/src/ziro/graph/graph.py` → pass `provider` to window calls
- `packages/ziro-core/src/ziro/runtime/runner.py` → pass `provider` to window + attachments calls
- `packages/ziro-core/src/ziro/queue/worker.py` → pass `provider` to `build_human_message`
- `app/tui/app.py`, `app/tui/screens/info_modals.py` → model pickers list via `capabilities.list_models(provider)`
- `tests/test_llm_adapter.py` → `_build` helper to `Connection`/`GenParams`
- `tests/test_llm_factory.py` → `_kwargs` helper + resolver monkeypatch
- `tests/test_compaction.py` → 1 monkeypatch-lambda arity
- `tests/test_multimodal.py` → 4 monkeypatch-lambda arities
- `CLAUDE.md` → LLM section describes the new registry/providers/capabilities layout

---

### Task 1: Normalized types (`llm/models.py`)

**Files:**
- Create: `packages/ziro-core/src/ziro/llm/models.py`
- Test: `tests/test_llm_models.py`

**Interfaces:**
- Produces:
  - `Connection(api_key: str, base_url: str | None = None, headers: dict[str,str] = {})` (frozen)
  - `GenParams(max_tokens: int | None = None, reasoning_effort: str | None = None, temperature: float | None = None)` (frozen)
  - `ConnectionResolver` Protocol: `resolve() -> Connection`
  - `CapabilitySource` Protocol: `list_models() -> list[str]`, `context_length(model) -> int|None`, `max_completion_tokens(model) -> int|None`, `supports_parameter(model, parameter) -> bool|None`, `supports_multimodal(model) -> bool|None`
  - `ProviderSpec(name: str, adapter_cls: type[LLMAdapter], capabilities: CapabilitySource, connection: ConnectionResolver, stub: bool = False)` (frozen)

- [ ] **Step 1: Write the failing test**

Create `tests/test_llm_models.py`:

```python
"""Tests for the normalized provider contracts."""

from __future__ import annotations

from ziro.llm.models import (
    CapabilitySource,
    Connection,
    ConnectionResolver,
    GenParams,
    ProviderSpec,
)


def test_connection_defaults():
    c = Connection(api_key="k")
    assert c.api_key == "k"
    assert c.base_url is None
    assert c.headers == {}


def test_genparams_defaults():
    p = GenParams()
    assert (p.max_tokens, p.reasoning_effort, p.temperature) == (None, None, None)


class _Caps:
    def list_models(self): return ["a", "b"]
    def context_length(self, model): return 1
    def max_completion_tokens(self, model): return 2
    def supports_parameter(self, model, parameter): return True
    def supports_multimodal(self, model): return False


class _Conn:
    def resolve(self): return Connection(api_key="k")


def test_provider_spec_fields_and_structural_protocols():
    class _Adapter: ...

    spec = ProviderSpec(
        name="x", adapter_cls=_Adapter, capabilities=_Caps(), connection=_Conn()
    )
    assert spec.name == "x"
    assert spec.stub is False
    # Protocols are structural (runtime_checkable):
    assert isinstance(_Caps(), CapabilitySource)
    assert isinstance(_Conn(), ConnectionResolver)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_llm_models.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ziro.llm.models'`

- [ ] **Step 3: Write minimal implementation**

Create `packages/ziro-core/src/ziro/llm/models.py`:

```python
"""Normalized provider contracts — the shapes every LLM provider fills in.

A provider is described by one ``ProviderSpec`` (its adapter class, capability
source, and connection resolver), stored in ``ziro.llm.registry``. These are the
only "fill-in-the-blanks" a new provider implements; nothing else in the codebase
changes to add one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from ziro.llm.adapter import LLMAdapter


@dataclass(frozen=True)
class Connection:
    """Resolved connection details for one provider call."""

    api_key: str
    base_url: str | None = None  # None for native SDKs that take no base_url
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class GenParams:
    """Provider-neutral generation parameters (gated per-model by the adapter)."""

    max_tokens: int | None = None
    reasoning_effort: str | None = None
    temperature: float | None = None


@runtime_checkable
class ConnectionResolver(Protocol):
    """Resolves a provider's ``Connection`` from the environment at call time."""

    def resolve(self) -> Connection: ...


@runtime_checkable
class CapabilitySource(Protocol):
    """Per-provider capability lookups, sourced LIVE from the provider's own
    authoritative source (see the design spec's "Live source of truth")."""

    def list_models(self) -> list[str]: ...  # the provider's own model list, live
    def context_length(self, model: str) -> int | None: ...
    def max_completion_tokens(self, model: str) -> int | None: ...
    def supports_parameter(self, model: str, parameter: str) -> bool | None: ...
    def supports_multimodal(self, model: str) -> bool | None: ...


@dataclass(frozen=True)
class ProviderSpec:
    """Everything the registry needs to build and describe one provider."""

    name: str
    adapter_cls: type["LLMAdapter"]
    capabilities: CapabilitySource
    connection: ConnectionResolver
    stub: bool = False
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_llm_models.py -v`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/models.py tests/test_llm_models.py
git commit -m "feat(llm): normalized provider contracts (Connection/GenParams/ProviderSpec)"
```

---

### Task 2: OpenRouter capability wrapper (`providers/openrouter/catalog.py`)

**Files:**
- Create: `packages/ziro-core/src/ziro/llm/providers/__init__.py` (empty)
- Create: `packages/ziro-core/src/ziro/llm/providers/openrouter/__init__.py` (empty for now — filled in Task 5)
- Create: `packages/ziro-core/src/ziro/llm/providers/openrouter/catalog.py`
- Test: `tests/test_openrouter_capabilities.py`

**Interfaces:**
- Consumes: `ziro.llm.openrouter_catalog` module functions (`list_model_ids`, `get_context_length`, `get_max_completion_tokens`, `supports_parameter`, `supports_multimodal`) — UNCHANGED client.
- Produces: `OpenRouterCapabilities` (implements `CapabilitySource`); `CAPABILITIES = OpenRouterCapabilities()` singleton.

- [ ] **Step 1: Write the failing test**

Create `tests/test_openrouter_capabilities.py`:

```python
"""The OpenRouter CapabilitySource delegates to the low-level catalog client."""

from __future__ import annotations

import pytest

from ziro.llm import openrouter_catalog as client
from ziro.llm.openrouter_catalog import ModelSpec
from ziro.llm.providers.openrouter.catalog import CAPABILITIES


@pytest.fixture(autouse=True)
def _seed(monkeypatch):
    # Delegation must observe monkeypatches on the low-level client's globals.
    monkeypatch.setattr(
        client,
        "_CATALOG",
        {"m": ModelSpec("m", 128000, 4096, frozenset({"max_tokens", "image_url"}))},
    )


def test_delegates_context_length():
    assert CAPABILITIES.context_length("m") == 128000


def test_delegates_max_completion_tokens():
    assert CAPABILITIES.max_completion_tokens("m") == 4096


def test_delegates_supports_parameter():
    assert CAPABILITIES.supports_parameter("m", "max_tokens") is True
    assert CAPABILITIES.supports_parameter("m", "reasoning") is False


def test_delegates_supports_multimodal():
    assert CAPABILITIES.supports_multimodal("m") is True


def test_delegates_list_models():
    # list_models() is the provider's own live model list (here, the seeded catalog).
    assert CAPABILITIES.list_models() == ["m"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_openrouter_capabilities.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ziro.llm.providers'`

- [ ] **Step 3: Write minimal implementation**

Create `packages/ziro-core/src/ziro/llm/providers/__init__.py`:

```python
"""Per-provider subpackages. Each provider folder ships its adapter + capability
source and is bundled into a ``ProviderSpec`` (see ``ziro.llm.registry``)."""
```

Create `packages/ziro-core/src/ziro/llm/providers/openrouter/__init__.py`:

```python
"""The OpenRouter provider. (PROVIDER descriptor is defined in Task 5.)"""
```

Create `packages/ziro-core/src/ziro/llm/providers/openrouter/catalog.py`:

```python
"""OpenRouter capability source — the ``CapabilitySource`` adapter over the
low-level ``ziro.llm.openrouter_catalog`` client (the ``/models`` fetch + cache).

The client stays in ``ziro.llm.openrouter_catalog`` (it is monkeypatched by the
existing catalog/compaction/startup tests); this thin wrapper implements the
provider-neutral protocol by delegating to it at call time, so a patch on the
client's globals is observed here transparently.
"""

from __future__ import annotations

from ziro.llm import openrouter_catalog as _client


class OpenRouterCapabilities:
    """Implements ``ziro.llm.models.CapabilitySource`` for OpenRouter."""

    def list_models(self) -> list[str]:
        return _client.list_model_ids()

    def context_length(self, model: str) -> int | None:
        return _client.get_context_length(model)

    def max_completion_tokens(self, model: str) -> int | None:
        return _client.get_max_completion_tokens(model)

    def supports_parameter(self, model: str, parameter: str) -> bool | None:
        return _client.supports_parameter(model, parameter)

    def supports_multimodal(self, model: str) -> bool | None:
        return _client.supports_multimodal(model)


CAPABILITIES = OpenRouterCapabilities()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_openrouter_capabilities.py -v`
Expected: PASS (5 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/providers/ tests/test_openrouter_capabilities.py
git commit -m "feat(llm): OpenRouter CapabilitySource wrapper over the catalog client"
```

---

### Task 3: Connection resolver (`llm/connection.py`)

**Files:**
- Create: `packages/ziro-core/src/ziro/llm/connection.py`
- Test: `tests/test_llm_connection.py`

**Interfaces:**
- Consumes: `ziro.core.config` (`get_api_key`, `OPENROUTER_BASE_URL`, `OPENROUTER_HEADERS`) — imported inside `resolve()` so the key is read at call time.
- Produces: `OpenRouterConnection` (implements `ConnectionResolver`) → `Connection`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_llm_connection.py`:

```python
"""The OpenRouter connection resolver reads env at call time."""

from __future__ import annotations

from ziro.llm.connection import OpenRouterConnection


def test_resolve_reads_key_at_call_time(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "key-1")
    resolver = OpenRouterConnection()
    assert resolver.resolve().api_key == "key-1"
    monkeypatch.setenv("OPENROUTER_API_KEY", "key-2")
    assert resolver.resolve().api_key == "key-2"  # re-read, not frozen at import


def test_resolve_base_url_and_headers():
    from ziro.core.config import OPENROUTER_BASE_URL

    conn = OpenRouterConnection().resolve()
    assert conn.base_url == OPENROUTER_BASE_URL
    assert "HTTP-Referer" in conn.headers
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_llm_connection.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ziro.llm.connection'`

- [ ] **Step 3: Write minimal implementation**

Create `packages/ziro-core/src/ziro/llm/connection.py`:

```python
"""Per-provider connection resolvers: env → ``Connection`` at call time."""

from __future__ import annotations

from ziro.llm.models import Connection


class OpenRouterConnection:
    """Resolves the OpenRouter ``Connection`` from env on each call, so an
    in-session key/model change (F28 ``/settings``) is picked up on the next
    (re)build — mirrors the pre-registry ``get_api_key()`` call-time read."""

    def resolve(self) -> Connection:
        from ziro.core.config import (
            OPENROUTER_BASE_URL,
            OPENROUTER_HEADERS,
            get_api_key,
        )

        return Connection(
            api_key=get_api_key(),
            base_url=OPENROUTER_BASE_URL,
            headers=dict(OPENROUTER_HEADERS),
        )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_llm_connection.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/connection.py tests/test_llm_connection.py
git commit -m "feat(llm): OpenRouter connection resolver (env → Connection at call time)"
```

---

### Task 4: Move adapter + normalized `build()` (`providers/openrouter/adapter.py`)

**Files:**
- Create: `packages/ziro-core/src/ziro/llm/providers/openrouter/adapter.py`
- Modify (→ shim): `packages/ziro-core/src/ziro/llm/openrouter_adapter.py`
- Modify (transitional): `packages/ziro-core/src/ziro/llm/factory.py`
- Modify: `tests/test_llm_adapter.py` (the `_build` helper only)

**Interfaces:**
- Consumes: `Connection`, `GenParams` (Task 1); `ziro.llm.openrouter_catalog.supports_parameter`/`get_context_length`/`get_max_completion_tokens` (unchanged client).
- Produces: `OpenrouterAdapter.build(*, model: str, connection: Connection, params: GenParams, retry_cfg: RetryConfig | None = None) -> OpenrouterAdapter`. `ziro.llm.openrouter_adapter.OpenrouterAdapter` remains importable (shim). `ziro.llm.factory.build_adapter` keeps its flat external signature this task (adapts internally).

- [ ] **Step 1: Update the failing test (drive the new `build()` signature)**

In `tests/test_llm_adapter.py`, replace the `_build` helper (currently lines ~46-52) with:

```python
def _build(retry_cfg=None, **kw):
    from ziro.llm.models import Connection, GenParams
    from ziro.llm.openrouter_adapter import OpenrouterAdapter

    model = kw.pop("model", "test/model")
    connection = Connection(
        api_key=kw.pop("api_key", "test-key"),
        base_url=kw.pop("base_url", "https://example.invalid/v1"),
        headers=kw.pop("headers", {}),
    )
    params = GenParams(
        max_tokens=kw.pop("max_tokens", None),
        reasoning_effort=kw.pop("reasoning_effort", None),
        temperature=kw.pop("temperature", None),
    )
    return OpenrouterAdapter.build(
        model=model, connection=connection, params=params, retry_cfg=retry_cfg
    )
```

(Every other test body in the file is unchanged; the two catalog tests still
`monkeypatch.setattr(catalog, "_CATALOG", ...)` where `catalog = ziro.llm.openrouter_catalog`, which the moved adapter still reads.)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_llm_adapter.py -v`
Expected: FAIL — `OpenrouterAdapter.build()` still has the old flat signature, so `TypeError: build() got an unexpected keyword argument 'connection'`.

- [ ] **Step 3: Create the moved adapter with the normalized `build()`**

Create `packages/ziro-core/src/ziro/llm/providers/openrouter/adapter.py`:

```python
"""OpenrouterAdapter: the LLMAdapter backed by OpenRouter via langchain-openai's
ChatOpenAI. Relocated from ``ziro.llm.openrouter_adapter`` (kept as a shim)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, BaseMessageChunk
from langchain_core.runnables import Runnable, RunnableConfig
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from ziro.core.retry import RetryConfig, apply_retry
from ziro.llm.adapter import LLMAdapter
from ziro.llm.models import Connection, GenParams


class OpenrouterAdapter(LLMAdapter):
    """Wraps a ``ChatOpenAI`` pointed at OpenRouter, with retry applied once at
    construction (and re-applied on ``bind_tools``)."""

    def __init__(self, chat_model: ChatOpenAI, retry_cfg: RetryConfig | None = None):
        self._chat_model = chat_model
        self._retry_cfg = retry_cfg or RetryConfig()
        self._runnable: Runnable = apply_retry(chat_model, self._retry_cfg)

    @classmethod
    def build(
        cls,
        *,
        model: str,
        connection: Connection,
        params: GenParams,
        retry_cfg: RetryConfig | None = None,
    ) -> "OpenrouterAdapter":
        """Construct the underlying ``ChatOpenAI`` with OpenRouter-catalog-gated
        kwargs, then wrap it. ``max_tokens``/``reasoning`` are sent only when the
        model's OpenRouter catalog entry advertises support (or the catalog is
        unavailable, in which case we stay permissive).

        ``ChatOpenAI`` and ``supports_parameter`` are imported here (not at module
        top) so tests can monkeypatch them at their source on every call.
        """
        from langchain_openai import ChatOpenAI as _ChatOpenAI

        from ziro.llm.openrouter_catalog import supports_parameter

        kwargs: dict = {}
        if params.max_tokens and supports_parameter(model, "max_tokens") is not False:
            kwargs["max_completion_tokens"] = params.max_tokens
        effort = (params.reasoning_effort or "").strip().lower()
        if effort == "off":
            effort = ""
        if effort and supports_parameter(model, "reasoning") is not False:
            kwargs["extra_body"] = {"reasoning": {"effort": effort}}
        if params.temperature is not None:
            kwargs["temperature"] = params.temperature

        chat_model = _ChatOpenAI(
            model=model,
            api_key=SecretStr(connection.api_key),
            base_url=connection.base_url,
            default_headers=connection.headers or {},
            **kwargs,
        )
        return cls(chat_model, retry_cfg)

    @property
    def model(self) -> str:
        return self._chat_model.model_name

    @property
    def chat_model(self) -> ChatOpenAI:
        """Escape hatch to the raw, un-retried ``ChatOpenAI`` — for introspection
        and tests. Application code should use ``invoke``/``stream``."""
        return self._chat_model

    @property
    def runnable(self) -> Runnable:
        """The retry-wrapped Runnable actually used for invoke/stream."""
        return self._runnable

    def invoke(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> BaseMessage:
        return self._runnable.invoke(messages, config)

    async def ainvoke(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> BaseMessage:
        return await self._runnable.ainvoke(messages, config)

    def stream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> Iterator[BaseMessageChunk]:
        yield from self._runnable.stream(messages, config)

    async def astream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> AsyncIterator[BaseMessageChunk]:
        async for chunk in self._runnable.astream(messages, config):
            yield chunk

    def bind_tools(self, tools: list[BaseTool]) -> "OpenrouterAdapter":
        bound = self._chat_model.bind_tools(tools)
        new = OpenrouterAdapter.__new__(OpenrouterAdapter)
        new._chat_model = self._chat_model
        new._retry_cfg = self._retry_cfg
        new._runnable = apply_retry(bound, self._retry_cfg)
        return new

    def context_window(self) -> int | None:
        from ziro.llm.openrouter_catalog import get_context_length

        return get_context_length(self.model)

    def max_output_tokens(self) -> int | None:
        from ziro.llm.openrouter_catalog import get_max_completion_tokens

        return get_max_completion_tokens(self.model)

    def supports(self, parameter: str) -> bool | None:
        from ziro.llm.openrouter_catalog import supports_parameter

        return supports_parameter(self.model, parameter)
```

- [ ] **Step 4: Replace `llm/openrouter_adapter.py` with a shim**

Overwrite `packages/ziro-core/src/ziro/llm/openrouter_adapter.py` entirely:

```python
"""Deprecated shim — ``OpenrouterAdapter`` moved to
``ziro.llm.providers.openrouter.adapter``. Import from there in new code.
Kept so existing ``ziro.llm.openrouter_adapter`` importers (tests, ``app.*``
aliases) keep working.
"""

from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter  # noqa: F401

__all__ = ["OpenrouterAdapter"]
```

- [ ] **Step 5: Adapt the transitional factory to the new `build()`**

In `packages/ziro-core/src/ziro/llm/factory.py`, replace the `return cls.build(...)` block (currently the final statement of `build_adapter`) so the still-flat external signature builds a `Connection`/`GenParams`:

```python
    from ziro.llm.models import Connection, GenParams

    conn = Connection(api_key=api_key, base_url=base_url, headers=headers or {})
    params = GenParams(
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
        temperature=temperature,
    )
    return cls.build(model=model, connection=conn, params=params, retry_cfg=retry_cfg)
```

(The function's parameter list — `provider, *, model, api_key, base_url, headers=None, max_tokens=None, reasoning_effort=None, temperature=None, retry_cfg=None` — is unchanged this task, so `core/config.py` and `test_llm_factory.py` still pass. Task 6 replaces this file with a shim.)

- [ ] **Step 6: Run the affected tests**

Run: `uv run pytest tests/test_llm_adapter.py tests/test_llm_factory.py tests/test_config.py -v`
Expected: PASS (all). `test_llm_adapter` drives the new `build()`; `test_llm_factory`/`test_config` pass because `factory.build_adapter` still accepts flat kwargs and adapts them.

- [ ] **Step 7: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/providers/openrouter/adapter.py \
        packages/ziro-core/src/ziro/llm/openrouter_adapter.py \
        packages/ziro-core/src/ziro/llm/factory.py \
        tests/test_llm_adapter.py
git commit -m "refactor(llm): move OpenrouterAdapter to provider folder; normalize build() to Connection/GenParams"
```

---

### Task 5: Registry + provider descriptor + config cutover

**Files:**
- Create: `packages/ziro-core/src/ziro/llm/registry.py`
- Modify: `packages/ziro-core/src/ziro/llm/providers/openrouter/__init__.py` (fill in `PROVIDER`)
- Modify (→ shim): `packages/ziro-core/src/ziro/llm/factory.py`
- Modify: `packages/ziro-core/src/ziro/core/config.py` (3 `build_adapter` calls)
- Modify: `tests/test_llm_factory.py` (`_kwargs` + resolver monkeypatch)

**Interfaces:**
- Consumes: `openrouter.PROVIDER` (this task), `GenParams` (Task 1).
- Produces:
  - `ziro.llm.registry.get_provider(provider: str | None) -> ProviderSpec` (unknown → `ValueError`)
  - `ziro.llm.registry.build_adapter(provider: str | None, *, model: str, max_tokens=None, reasoning_effort=None, temperature=None, retry_cfg=None) -> LLMAdapter`
  - `ziro.llm.registry.DEFAULT_PROVIDER = "openrouter"`, `_PROVIDERS: dict[str, ProviderSpec]`
  - `ziro.llm.factory.build_adapter` re-exports the registry one (shim).

- [ ] **Step 1: Fill in the OpenRouter provider descriptor**

Overwrite `packages/ziro-core/src/ziro/llm/providers/openrouter/__init__.py`:

```python
"""The OpenRouter provider descriptor — bundles the adapter, capability source,
and connection resolver into one ``ProviderSpec`` for the registry."""

from __future__ import annotations

from ziro.llm.connection import OpenRouterConnection
from ziro.llm.models import ProviderSpec
from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter
from ziro.llm.providers.openrouter.catalog import CAPABILITIES

PROVIDER = ProviderSpec(
    name="openrouter",
    adapter_cls=OpenrouterAdapter,
    capabilities=CAPABILITIES,
    connection=OpenRouterConnection(),
)
```

- [ ] **Step 2: Write the failing registry test**

Update `tests/test_llm_factory.py` in full:

```python
"""Tests for the LLM provider registry."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _fake_conn(monkeypatch):
    # Inject a fake Connection so no real env / key is needed.
    from ziro.llm.connection import OpenRouterConnection
    from ziro.llm.models import Connection

    monkeypatch.setattr(
        OpenRouterConnection,
        "resolve",
        lambda self: Connection(
            api_key="k", base_url="https://example.invalid/v1", headers={}
        ),
    )


def _kwargs(**over):
    kw = dict(model="m")
    kw.update(over)
    return kw


def test_build_adapter_default_provider_is_openrouter():
    from ziro.llm.factory import build_adapter
    from ziro.llm.openrouter_adapter import OpenrouterAdapter

    adapter = build_adapter(None, **_kwargs())
    assert isinstance(adapter, OpenrouterAdapter)


def test_build_adapter_explicit_openrouter():
    from ziro.llm.factory import build_adapter
    from ziro.llm.openrouter_adapter import OpenrouterAdapter

    adapter = build_adapter("openrouter", **_kwargs())
    assert isinstance(adapter, OpenrouterAdapter)


def test_build_adapter_unknown_provider_raises():
    from ziro.llm.factory import build_adapter

    with pytest.raises(ValueError, match="Unknown LLM provider 'bogus'"):
        build_adapter("bogus", **_kwargs())


def test_build_adapter_threads_retry_cfg():
    from ziro.core.retry import RetryConfig
    from ziro.llm.factory import build_adapter

    adapter = build_adapter(None, retry_cfg=RetryConfig(enabled=False), **_kwargs())
    assert adapter.runnable is adapter.chat_model


def test_get_provider_unknown_raises():
    from ziro.llm.registry import get_provider

    with pytest.raises(ValueError, match="Unknown LLM provider 'ghost'"):
        get_provider("ghost")


def test_anthropic_is_not_registered():
    # The scaffold exists on disk but must not be selectable.
    from ziro.llm.registry import _PROVIDERS

    assert "anthropic" not in _PROVIDERS
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_llm_factory.py -v`
Expected: FAIL — `test_build_adapter_default_provider_is_openrouter` fails because `factory.build_adapter` still requires `api_key`/`base_url` (flat signature), so `build_adapter(None, model="m")` raises `TypeError: missing ... 'api_key'`; `test_get_provider_unknown_raises` fails with `ModuleNotFoundError: ziro.llm.registry`.

- [ ] **Step 4: Create the registry**

Create `packages/ziro-core/src/ziro/llm/registry.py`:

```python
"""Central LLM provider registry: provider name → ``ProviderSpec``.

The one place that knows every provider. Adding a provider is: write its folder
under ``ziro/llm/providers/<name>/`` and add one line to ``_PROVIDERS``.
"""

from __future__ import annotations

from ziro.core.retry import RetryConfig
from ziro.llm.adapter import LLMAdapter
from ziro.llm.models import GenParams, ProviderSpec
from ziro.llm.providers import openrouter

# from ziro.llm.providers import anthropic  # inert scaffold — uncomment + wire to enable

DEFAULT_PROVIDER = "openrouter"

_PROVIDERS: dict[str, ProviderSpec] = {
    "openrouter": openrouter.PROVIDER,
    # "anthropic": anthropic.PROVIDER,  # uncomment + wire when the SDK adapter is implemented
}


def get_provider(provider: str | None) -> ProviderSpec:
    """Resolve a provider descriptor. ``None`` → ``DEFAULT_PROVIDER``. Unknown
    provider fails fast — no silent fallback to a different provider."""
    resolved = provider or DEFAULT_PROVIDER
    spec = _PROVIDERS.get(resolved)
    if spec is None:
        raise ValueError(
            f"Unknown LLM provider '{resolved}'. Available: {sorted(_PROVIDERS)}"
        )
    return spec


def build_adapter(
    provider: str | None,
    *,
    model: str,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
    temperature: float | None = None,
    retry_cfg: RetryConfig | None = None,
) -> LLMAdapter:
    """Build the adapter for ``provider`` — resolve its connection from the
    provider's own resolver, then hand the adapter a clean ``Connection`` +
    ``GenParams``."""
    spec = get_provider(provider)
    conn = spec.connection.resolve()
    params = GenParams(
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
        temperature=temperature,
    )
    return spec.adapter_cls.build(
        model=model, connection=conn, params=params, retry_cfg=retry_cfg
    )
```

- [ ] **Step 5: Replace `factory.py` with a shim**

Overwrite `packages/ziro-core/src/ziro/llm/factory.py` entirely:

```python
"""Deprecated shim — the provider registry moved to ``ziro.llm.registry``.
Import ``build_adapter`` from there in new code."""

from ziro.llm.registry import DEFAULT_PROVIDER, build_adapter  # noqa: F401

__all__ = ["build_adapter", "DEFAULT_PROVIDER"]
```

- [ ] **Step 6: Update `core/config.py` to the connection-free `build_adapter`**

In `packages/ziro-core/src/ziro/core/config.py`, the three `build_adapter(...)` calls drop `api_key` / `base_url` / `headers`.

`get_reflection_llm` (currently ~lines 411-420) → replace the `build_adapter(...)` call with:

```python
    return build_adapter(
        provider,
        model=cfg.reflect_model or model or OPENROUTER_MODEL,
        max_tokens=cfg.reflect_max_tokens,
        temperature=0.0,
        retry_cfg=retry_cfg,
    )
```

`get_summary_llm` (currently ~lines 463-472) → replace with:

```python
    return build_adapter(
        provider,
        model=cfg.summary_model or model or OPENROUTER_MODEL,
        max_tokens=cfg.summary_max_tokens,
        temperature=0.0,
        retry_cfg=retry_cfg,
    )
```

`get_llm` (currently ~lines 516-525) → replace with:

```python
    return build_adapter(
        provider,
        model=resolved_model,
        max_tokens=max_tokens,
        reasoning_effort=effort,
        retry_cfg=retry_cfg,
    )
```

(`get_api_key`, `OPENROUTER_BASE_URL`, `OPENROUTER_HEADERS` stay defined in `config.py` — they are now consumed by `OpenRouterConnection.resolve()`. Leave them; do not delete.)

- [ ] **Step 7: Run the affected tests**

Run: `uv run pytest tests/test_llm_factory.py tests/test_config.py tests/test_llm_adapter.py -v`
Expected: PASS (all).

- [ ] **Step 8: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/registry.py \
        packages/ziro-core/src/ziro/llm/providers/openrouter/__init__.py \
        packages/ziro-core/src/ziro/llm/factory.py \
        packages/ziro-core/src/ziro/core/config.py \
        tests/test_llm_factory.py
git commit -m "feat(llm): central provider registry; config builds via registry (no connection kwargs)"
```

---

### Task 6: Capability facade + route TUI model pickers (`llm/capabilities.py`)

**Files:**
- Create: `packages/ziro-core/src/ziro/llm/capabilities.py`
- Modify: `app/tui/app.py`, `app/tui/screens/info_modals.py` (pickers → facade)
- Test: `tests/test_llm_capabilities.py`

**Interfaces:**
- Consumes: `ziro.llm.registry.get_provider` (lazy import inside functions to avoid a cycle).
- Produces (provider-neutral facade):
  - `list_models(provider: str | None = None) -> list[str]`
  - `get_context_length(model: str | None, provider: str | None = None) -> int | None`
  - `get_max_completion_tokens(model: str | None, provider: str | None = None) -> int | None`
  - `supports_parameter(model: str | None, provider: str | None, parameter: str) -> bool | None`
  - `supports_multimodal(model: str | None, provider: str | None = None) -> bool | None`

- [ ] **Step 1: Write the failing test**

Create `tests/test_llm_capabilities.py`:

```python
"""The provider-neutral capability facade dispatches by provider."""

from __future__ import annotations

import pytest

from ziro.llm import capabilities
from ziro.llm import openrouter_catalog as client
from ziro.llm.openrouter_catalog import ModelSpec


@pytest.fixture(autouse=True)
def _seed(monkeypatch):
    monkeypatch.setattr(
        client,
        "_CATALOG",
        {"m": ModelSpec("m", 200000, 8192, frozenset({"max_tokens", "image_url"}))},
    )


def test_default_provider_matches_explicit_openrouter():
    assert capabilities.get_context_length("m") == 200000
    assert capabilities.get_context_length("m", "openrouter") == 200000


def test_max_completion_tokens():
    assert capabilities.get_max_completion_tokens("m") == 8192


def test_supports_parameter():
    assert capabilities.supports_parameter("m", "openrouter", "max_tokens") is True
    assert capabilities.supports_parameter("m", None, "reasoning") is False


def test_supports_multimodal():
    assert capabilities.supports_multimodal("m") is True


def test_none_model_returns_none():
    assert capabilities.get_context_length(None) is None
    assert capabilities.supports_multimodal(None) is None


def test_list_models_dispatches_to_provider_source():
    # The active provider's own model list (here, the seeded OpenRouter catalog).
    assert capabilities.list_models() == ["m"]
    assert capabilities.list_models("openrouter") == ["m"]


def test_unknown_provider_raises():
    with pytest.raises(ValueError, match="Unknown LLM provider 'ghost'"):
        capabilities.get_context_length("m", "ghost")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_llm_capabilities.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ziro.llm.capabilities'`

- [ ] **Step 3: Write minimal implementation**

Create `packages/ziro-core/src/ziro/llm/capabilities.py`:

```python
"""Provider-neutral capability facade.

Dispatches per-model capability lookups to the active provider's
``CapabilitySource``. Provider-neutral consumers (compaction, attachments) call
these instead of importing any provider module. ``provider=None`` → the default
provider, so a single-provider deployment is byte-identical to before this facade
existed.

The registry is imported lazily inside each function to avoid an import cycle
(registry → providers → catalog).
"""

from __future__ import annotations


def _caps(provider: str | None):
    from ziro.llm.registry import get_provider

    return get_provider(provider).capabilities


def list_models(provider: str | None = None) -> list[str]:
    """The active provider's own model list, live from its source."""
    return _caps(provider).list_models()


def get_context_length(model: str | None, provider: str | None = None) -> int | None:
    if not model:
        return None
    return _caps(provider).context_length(model)


def get_max_completion_tokens(
    model: str | None, provider: str | None = None
) -> int | None:
    if not model:
        return None
    return _caps(provider).max_completion_tokens(model)


def supports_parameter(
    model: str | None, provider: str | None, parameter: str
) -> bool | None:
    if not model:
        return None
    return _caps(provider).supports_parameter(model, parameter)


def supports_multimodal(model: str | None, provider: str | None = None) -> bool | None:
    if not model:
        return None
    return _caps(provider).supports_multimodal(model)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_llm_capabilities.py -v`
Expected: PASS (7 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/capabilities.py tests/test_llm_capabilities.py
git commit -m "feat(llm): provider-neutral capability facade (dispatch by provider)"
```

- [ ] **Step 6: Route the two TUI model pickers through the facade**

The model pickers currently call `openrouter_catalog.list_model_ids()` directly,
hardcoding OpenRouter. Route them through the facade so they list the *active
provider's* models from *its* source. For OpenRouter (default) the facade
delegates to the unchanged `list_model_ids()`, so `test_tui`'s patches of
`ziro.llm.openrouter_catalog.list_model_ids` still fire and behavior is identical.

In `app/tui/app.py` (~lines 378-380), change:
```python
        from ziro.llm.openrouter_catalog import list_model_ids

        return list_model_ids()
```
to:
```python
        from ziro.llm.capabilities import list_models

        return list_models()
```

In `app/tui/screens/info_modals.py` (~lines 186-189), change:
```python
        from ziro.llm.openrouter_catalog import list_model_ids

        ...
            self._all_models = list_model_ids()
```
to:
```python
        from ziro.llm.capabilities import list_models

        ...
            self._all_models = list_models()
```

(Both default to `provider=None` → OpenRouter for now; a future active-provider
selection passes it explicitly. The comment at `info_modals.py:149` about
`list_model_ids` being disk-cached + torch-free still holds — the facade adds only
a dict lookup over the same client.)

- [ ] **Step 7: Verify the TUI tests still pass (delegation transparency)**

Run: `uv run pytest tests/test_tui.py -v`
Expected: PASS — `test_tui` patches `ziro.llm.openrouter_catalog.list_model_ids`,
which the facade → `OpenRouterCapabilities.list_models()` → `_client.list_model_ids()`
chain reads at call time, so the patches still take effect unchanged.

- [ ] **Step 8: Commit the picker routing**

```bash
git add app/tui/app.py app/tui/screens/info_modals.py
git commit -m "refactor(tui): model pickers list via the capability facade (provider-aware)"
```

---

### Task 7: Migrate compaction to the facade + thread `provider`

**Files:**
- Modify: `packages/ziro-core/src/ziro/compaction/window.py`
- Modify: `packages/ziro-core/src/ziro/graph/graph.py` (2 call sites)
- Modify: `packages/ziro-core/src/ziro/core/config.py` (`get_agent_llm` path)
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (model-override path)
- Modify: `tests/test_compaction.py` (1 monkeypatch-lambda arity)

**Interfaces:**
- Consumes: `ziro.llm.capabilities.get_context_length` / `get_max_completion_tokens`.
- Produces (window.py public functions gain a trailing `provider: str | None = None`):
  - `resolve_context_window(model, cfg, provider=None) -> int`
  - `resolve_output_budget(model, cfg, provider=None) -> int`
  - `usable_input_budget(window, cfg, model=None, provider=None) -> int`
  - `trigger_tokens(window, cfg, model=None, provider=None) -> int`
  - `target_tokens(window, cfg, model=None, provider=None) -> int`
  - `resolve_tool_message_cap(window, cfg, model=None, provider=None) -> int | None`
  - `resolve_budget_gauge(used_tokens, model, cfg, provider=None) -> BudgetGauge`
  - `_lookup_openrouter_window(model, provider=None) -> int | None`

- [ ] **Step 1: Update the monkeypatch-lambda arity in the test**

In `tests/test_compaction.py`, change the `_lookup_openrouter_window` patch (currently ~lines 123-124) from:

```python
    monkeypatch.setattr(
        "ziro.compaction.window._lookup_openrouter_window", lambda model: None
    )
```

to:

```python
    monkeypatch.setattr(
        "ziro.compaction.window._lookup_openrouter_window",
        lambda model, provider=None: None,
    )
```

(All `_CATALOG` seeds and every assertion stay unchanged.)

- [ ] **Step 2: Run the compaction test to confirm current green (baseline)**

Run: `uv run pytest tests/test_compaction.py -v`
Expected: PASS (baseline — window.py not yet changed; the widened lambda is backward-compatible).

- [ ] **Step 3: Thread `provider` through `window.py` and switch to the facade**

In `packages/ziro-core/src/ziro/compaction/window.py`:

Replace `_lookup_openrouter_window` (currently ~lines 29-39):

```python
def _lookup_openrouter_window(model: str, provider: str | None = None) -> int | None:
    """Best-effort fetch of a model's context_length via the capability facade.

    Provider-neutral (``provider=None`` → the default provider). Network-guarded
    in the underlying catalog: any failure yields ``None`` so the caller falls
    through to the configured default.
    """
    from ziro.llm.capabilities import get_context_length

    return get_context_length(model, provider)
```

Replace `resolve_context_window` (currently ~lines 42-54):

```python
def resolve_context_window(
    model: str, cfg: CompactionConfig, provider: str | None = None
) -> int:
    """Resolve the active model's context window (override → lookup → default)."""
    if cfg.model_context_window is not None:
        return cfg.model_context_window
    looked_up = _lookup_openrouter_window(model, provider)
    if looked_up is not None:
        return looked_up
    logger.info(
        "compaction: context window for '{}' unresolved; using default {}",
        model,
        cfg.default_context_window,
    )
    return cfg.default_context_window
```

Replace the `resolve_output_budget` signature + its lookup (currently ~lines 57-84). Change the signature line and the `get_max_completion_tokens` import/call; the body arithmetic is unchanged:

```python
def resolve_output_budget(
    model: str | None, cfg: CompactionConfig, provider: str | None = None
) -> int:
```

and inside it replace:

```python
    from ziro.llm.openrouter_catalog import get_max_completion_tokens

    model_max = get_max_completion_tokens(model) if model else None
```

with:

```python
    from ziro.llm.capabilities import get_max_completion_tokens

    model_max = get_max_completion_tokens(model, provider) if model else None
```

Replace `resolve_tool_message_cap` (currently ~lines 87-102):

```python
def resolve_tool_message_cap(
    window: int,
    cfg: CompactionConfig,
    model: str | None = None,
    provider: str | None = None,
) -> int | None:
    """Effective per-ToolMessage ingestion cap, tightened for the model's window."""
    caps: list[int] = []
    if cfg.max_tool_message_tokens:
        caps.append(cfg.max_tool_message_tokens)
    if cfg.max_tool_message_pct:
        caps.append(
            int(usable_input_budget(window, cfg, model, provider) * cfg.max_tool_message_pct)
        )
    caps = [c for c in caps if c > 0]
    return min(caps) if caps else None
```

Replace `usable_input_budget` (currently ~lines 105-111):

```python
def usable_input_budget(
    window: int,
    cfg: CompactionConfig,
    model: str | None = None,
    provider: str | None = None,
) -> int:
    """Window minus the room the reply and non-``messages`` request parts need."""
    reserved = resolve_output_budget(model, cfg, provider)
    headroom = math.ceil(window * cfg.schema_headroom_pct)
    return max(0, window - reserved - headroom)
```

Replace `trigger_tokens` (currently ~lines 114-119):

```python
def trigger_tokens(
    window: int,
    cfg: CompactionConfig,
    model: str | None = None,
    provider: str | None = None,
) -> int:
    """High-water mark: compact when the whole request exceeds this."""
    pct_budget = int(usable_input_budget(window, cfg, model, provider) * cfg.trigger_pct)
    if cfg.absolute_trigger_cap:
        return min(pct_budget, cfg.absolute_trigger_cap)
    return pct_budget
```

Replace `target_tokens` (currently ~lines 122-124):

```python
def target_tokens(
    window: int,
    cfg: CompactionConfig,
    model: str | None = None,
    provider: str | None = None,
) -> int:
    """Low-water mark: drop oldest messages until the retained request is under this."""
    return int(usable_input_budget(window, cfg, model, provider) * cfg.target_pct)
```

Replace `resolve_budget_gauge` (currently ~lines 156-171):

```python
def resolve_budget_gauge(
    used_tokens: int,
    model: str | None,
    cfg: CompactionConfig,
    provider: str | None = None,
) -> BudgetGauge:
    """Bundle the meter's denominator + trip-line for ``used_tokens``.

    Pure + cheap: one window resolution (cached after first lookup) + arithmetic.
    Shares this file (and therefore the resolution order) with the real trigger,
    so the bar's red line is exactly ``trigger_tokens`` — single source of truth.
    """
    window = resolve_context_window(model or "", cfg, provider)
    usable = usable_input_budget(window, cfg, model, provider)
    trigger = trigger_tokens(window, cfg, model, provider)
    return BudgetGauge(used=used_tokens, usable=usable, trigger=trigger, window=window)
```

- [ ] **Step 4: Pass `provider` from the compaction callers**

In `packages/ziro-core/src/ziro/graph/graph.py`:
- Line ~59, change `window = resolve_context_window(model, cfg)` to:
  ```python
      window = resolve_context_window(model, cfg, profile.provider)
  ```
- Lines ~288-289, change to:
  ```python
          _window = resolve_context_window(_model, _compaction_cfg, profile.provider)
          _tool_cap = resolve_tool_message_cap(
              _window, _compaction_cfg, _model, profile.provider
          )
  ```

In `packages/ziro-core/src/ziro/core/config.py`, `get_agent_llm` (line ~544), change:
```python
    max_out = resolve_output_budget(profile.model or OPENROUTER_MODEL, cfg)
```
to:
```python
    max_out = resolve_output_budget(
        profile.model or OPENROUTER_MODEL, cfg, profile.provider
    )
```

In `packages/ziro-core/src/ziro/runtime/runner.py` (line ~258), change:
```python
            max_out = resolve_output_budget(
                self.model_override, self.profile.load_compaction_config()
            )
```
to:
```python
            max_out = resolve_output_budget(
                self.model_override,
                self.profile.load_compaction_config(),
                self.profile.provider,
            )
```

- [ ] **Step 5: Run the compaction + graph-touching tests**

Run: `uv run pytest tests/test_compaction.py -v`
Expected: PASS (all — default provider behavior is identical).

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/compaction/window.py \
        packages/ziro-core/src/ziro/graph/graph.py \
        packages/ziro-core/src/ziro/core/config.py \
        packages/ziro-core/src/ziro/runtime/runner.py \
        tests/test_compaction.py
git commit -m "refactor(compaction): budget math via capability facade; thread provider"
```

---

### Task 8: Migrate attachments to the facade + thread `provider`

**Files:**
- Modify: `packages/ziro-core/src/ziro/io/attachments.py`
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (`build_human_message` call ~line 566)
- Modify: `packages/ziro-core/src/ziro/queue/worker.py` (`build_human_message` call ~line 222)
- Modify: `tests/test_multimodal.py` (4 monkeypatch-lambda arities)

**Interfaces:**
- Consumes: `ziro.llm.capabilities.supports_multimodal`.
- Produces: `build_human_message(text, paths, model, cfg, provider: str | None = None) -> HumanMessage`.

- [ ] **Step 1: Update the 4 consumer monkeypatch lambdas**

In `tests/test_multimodal.py`, the four `ziro.io.attachments.supports_multimodal` patches (currently ~lines 204, 215, 224, 247) change from `lambda m: <val>` to `lambda m, provider=None: <val>`. For example:

```python
    monkeypatch.setattr("ziro.io.attachments.supports_multimodal", lambda m, provider=None: True)
```
```python
    monkeypatch.setattr("ziro.io.attachments.supports_multimodal", lambda m, provider=None: False)
```
```python
    monkeypatch.setattr("ziro.io.attachments.supports_multimodal", lambda m, provider=None: True)
```
```python
    monkeypatch.setattr("ziro.io.attachments.supports_multimodal", lambda m, provider=None: None)
```

(The catalog-level tests at lines ~132-196, which patch `ziro.llm.openrouter_catalog.get_model_spec` and call `model_specs.supports_multimodal("m")` directly on the unchanged client, are **not** touched.)

- [ ] **Step 2: Run the multimodal test to confirm current green (baseline)**

Run: `uv run pytest tests/test_multimodal.py -v`
Expected: PASS (baseline — attachments not yet changed; the widened lambdas are backward-compatible).

- [ ] **Step 3: Switch attachments to the facade + add `provider`**

In `packages/ziro-core/src/ziro/io/attachments.py`:

Change the import (currently ~line 23) from:
```python
from ziro.llm.openrouter_catalog import supports_multimodal
```
to:
```python
from ziro.llm.capabilities import supports_multimodal
```

Change the `build_human_message` signature (currently ~lines 109-114) to add `provider`:
```python
def build_human_message(
    text: str,
    paths: list[str],
    model: str | None,
    cfg: AttachmentConfig,
    provider: str | None = None,
) -> HumanMessage:
```

Change the capability call (currently ~line 127) from:
```python
    vision = supports_multimodal(model)  # True / False / None(unknown)
```
to:
```python
    vision = supports_multimodal(model, provider)  # True / False / None(unknown)
```

- [ ] **Step 4: Pass `provider` from the two callers**

In `packages/ziro-core/src/ziro/runtime/runner.py` (~lines 566-568), change:
```python
        human = build_human_message(
            clean_text, paths, self.active_model, self.attach_cfg
        )
```
to:
```python
        human = build_human_message(
            clean_text, paths, self.active_model, self.attach_cfg, self.profile.provider
        )
```

In `packages/ziro-core/src/ziro/queue/worker.py` (~lines 222-224), change:
```python
            human = build_human_message(
                clean, paths, profile.model, profile.load_attachment_config()
            )
```
to:
```python
            human = build_human_message(
                clean, paths, profile.model, profile.load_attachment_config(), profile.provider
            )
```

- [ ] **Step 5: Run the multimodal test**

Run: `uv run pytest tests/test_multimodal.py -v`
Expected: PASS (all — default provider behavior identical).

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/io/attachments.py \
        packages/ziro-core/src/ziro/runtime/runner.py \
        packages/ziro-core/src/ziro/queue/worker.py \
        tests/test_multimodal.py
git commit -m "refactor(io): multimodal gate via capability facade; thread provider"
```

---

### Task 9: Anthropic inert reference scaffold

**Files:**
- Create: `packages/ziro-core/src/ziro/llm/providers/anthropic/__init__.py`
- Create: `packages/ziro-core/src/ziro/llm/providers/anthropic/adapter.py`
- Create: `packages/ziro-core/src/ziro/llm/providers/anthropic/catalog.py`
- Test: `tests/test_anthropic_scaffold.py`

**Interfaces:**
- Produces (reference only — NOT registered): `AnthropicCapabilities` (`list_models()` = `# WIRE HERE` live `/v1/models`; documented fallback for context/max only), `AnthropicAdapter` (skeleton raising `NotImplementedError`), `PROVIDER` (`stub=True`).
- The registry line for anthropic stays commented (added in Task 5); this task asserts it is not registered.

- [ ] **Step 1: Write the failing test**

Create `tests/test_anthropic_scaffold.py`:

```python
"""The anthropic scaffold is an inert developer reference: importable, with a
static capability table, but NOT registered and NOT wired to any SDK."""

from __future__ import annotations

import pytest


def test_scaffold_modules_import():
    from ziro.llm.providers.anthropic import PROVIDER
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter
    from ziro.llm.providers.anthropic.catalog import AnthropicCapabilities

    assert PROVIDER.stub is True
    assert PROVIDER.adapter_cls is AnthropicAdapter
    assert isinstance(PROVIDER.capabilities, AnthropicCapabilities)


def test_fallback_capabilities_and_live_list_shape():
    from ziro.llm.providers.anthropic.catalog import AnthropicCapabilities

    caps = AnthropicCapabilities()
    # context/max come from the documented fallback (API doesn't expose them);
    # unknown model → None.
    assert caps.context_length("claude-opus-4-8") == 200000
    assert caps.context_length("ghost-model") is None
    # list_models() marks the live fetch (# WIRE HERE); while inert it returns the
    # documented keys so the shape is a real list[str].
    models = caps.list_models()
    assert isinstance(models, list) and "claude-opus-4-8" in models


def test_scaffold_is_not_registered():
    from ziro.llm.registry import _PROVIDERS, get_provider

    assert "anthropic" not in _PROVIDERS
    with pytest.raises(ValueError, match="Unknown LLM provider 'anthropic'"):
        get_provider("anthropic")


def test_adapter_methods_are_inert():
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter

    with pytest.raises(NotImplementedError):
        # No connection/params needed — the guard fires immediately.
        AnthropicAdapter(chat_client=None).invoke("hi")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_anthropic_scaffold.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ziro.llm.providers.anthropic'`

- [ ] **Step 3: Write the scaffold — capability table**

Create `packages/ziro-core/src/ziro/llm/providers/anthropic/catalog.py`:

```python
"""Anthropic capability source — INERT reference for the LIVE-first pattern.

Per the design spec's "Live source of truth": the model list must come from
Anthropic's OWN source, not a hand-maintained list. ``list_models()`` marks the
live fetch with ``# WIRE HERE``. Anthropic's models endpoint does NOT return a
context window or max-output, so ``_FALLBACK`` is the ONLY place a static value is
acceptable — a documented last resort for a datum with no live source. Update it
from Anthropic's published model docs, never as the model list itself.
"""

from __future__ import annotations

# Documented FALLBACK — context/max are NOT in Anthropic's /v1/models response.
# model id → (context_length, max_output_tokens). Update from published docs.
_FALLBACK: dict[str, tuple[int, int]] = {
    "claude-opus-4-8": (200_000, 32_000),
    "claude-sonnet-5": (200_000, 64_000),
    "claude-haiku-4-5": (200_000, 32_000),
}


class AnthropicCapabilities:
    """Implements ``ziro.llm.models.CapabilitySource`` — live model list + a
    documented fallback for the two capabilities the API doesn't expose."""

    def list_models(self) -> list[str]:
        # WIRE HERE: fetch Anthropic's own model list, TTL-cached like OpenRouter, e.g.
        #   import httpx
        #   resp = httpx.get("https://api.anthropic.com/v1/models",
        #                    headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
        #   return [m["id"] for m in resp.json()["data"]]
        # While inert (no key/network), fall back to the documented keys so a
        # developer sees the shape:
        return sorted(_FALLBACK)

    def context_length(self, model: str) -> int | None:
        # No live source (not in /v1/models) → documented fallback; None if unknown.
        row = _FALLBACK.get(model)
        return row[0] if row else None

    def max_completion_tokens(self, model: str) -> int | None:
        row = _FALLBACK.get(model)
        return row[1] if row else None

    def supports_parameter(self, model: str, parameter: str) -> bool | None:
        # Reference stub: extend when wiring the real adapter. None = "unknown"
        # so callers stay permissive, matching the OpenRouter convention.
        return None

    def supports_multimodal(self, model: str) -> bool | None:
        # Claude models accept image input; refine per-model when wiring for real.
        return True
```

- [ ] **Step 4: Write the scaffold — inert adapter**

Create `packages/ziro-core/src/ziro/llm/providers/anthropic/adapter.py`:

```python
"""AnthropicAdapter — INERT reference scaffold. NOT wired to any SDK.

This file shows the exact shape a native Anthropic adapter takes so a developer
can fill it in. Every real SDK touch-point is marked ``# WIRE HERE``. Nothing here
runs: the class is not registered (see ``ziro.llm.registry._PROVIDERS``), and its
call methods raise ``NotImplementedError``.

To wire it: install the ``anthropic`` SDK, uncomment the ``# WIRE HERE`` blocks,
implement the method bodies, set ``stub=False`` in ``__init__.py``'s ``PROVIDER``,
and uncomment the registry line in ``ziro.llm.registry``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, BaseMessageChunk
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool

from ziro.core.retry import RetryConfig
from ziro.llm.adapter import LLMAdapter
from ziro.llm.models import Connection, GenParams

_STUB_MSG = "anthropic adapter is a scaffold — see the WIRE HERE markers to implement"


class AnthropicAdapter(LLMAdapter):
    def __init__(self, chat_client, retry_cfg: RetryConfig | None = None):
        self._client = chat_client
        self._retry_cfg = retry_cfg or RetryConfig()

    @classmethod
    def build(
        cls,
        *,
        model: str,
        connection: Connection,
        params: GenParams,
        retry_cfg: RetryConfig | None = None,
    ) -> "AnthropicAdapter":
        # WIRE HERE: build the native client, e.g.
        #   from langchain_anthropic import ChatAnthropic
        #   client = ChatAnthropic(
        #       model=model,
        #       api_key=connection.api_key,
        #       max_tokens=params.max_tokens,
        #       thinking={"type": "enabled"} if params.reasoning_effort else None,
        #   )
        #   return cls(client, retry_cfg)
        raise NotImplementedError(_STUB_MSG)

    @property
    def model(self) -> str:
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE: return self._client.model

    def invoke(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> BaseMessage:
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE: return self._client.invoke(messages, config)

    async def ainvoke(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> BaseMessage:
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE: return await self._client.ainvoke(...)

    def stream(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> Iterator[BaseMessageChunk]:
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE: yield from self._client.stream(...)

    def astream(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> AsyncIterator[BaseMessageChunk]:
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE: async for c in self._client.astream(...): yield c

    def bind_tools(self, tools: list[BaseTool]) -> "AnthropicAdapter":
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE: wrap self._client.bind_tools(tools)

    def context_window(self) -> int | None:
        # WIRE HERE (optional): delegate to AnthropicCapabilities().context_length(self.model)
        raise NotImplementedError(_STUB_MSG)

    def max_output_tokens(self) -> int | None:
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE

    def supports(self, parameter: str) -> bool | None:
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE
```

- [ ] **Step 5: Write the scaffold — provider descriptor + connection reference**

Create `packages/ziro-core/src/ziro/llm/providers/anthropic/__init__.py`:

```python
"""The Anthropic provider — INERT reference scaffold, NOT registered.

``PROVIDER`` is defined so a developer sees the full shape, but it is deliberately
absent from ``ziro.llm.registry._PROVIDERS`` (that line is commented). To enable:
implement ``adapter.py``'s WIRE HERE markers, set ``stub=False`` below, and
uncomment the registry line in ``ziro.llm.registry``.
"""

from __future__ import annotations

from ziro.llm.models import Connection, ProviderSpec
from ziro.llm.providers.anthropic.adapter import AnthropicAdapter
from ziro.llm.providers.anthropic.catalog import AnthropicCapabilities


class AnthropicConnection:
    """Reference resolver — reads ``ANTHROPIC_API_KEY`` (no base_url for the
    native SDK). Wired the same way as ``OpenRouterConnection`` when enabled."""

    def resolve(self) -> Connection:
        import os

        # WIRE HERE: confirm the env var name your deployment uses.
        return Connection(api_key=os.getenv("ANTHROPIC_API_KEY", ""), base_url=None)


PROVIDER = ProviderSpec(
    name="anthropic",
    adapter_cls=AnthropicAdapter,
    capabilities=AnthropicCapabilities(),
    connection=AnthropicConnection(),
    stub=True,
)
```

- [ ] **Step 6: Run test to verify it passes**

Run: `uv run pytest tests/test_anthropic_scaffold.py -v`
Expected: PASS (4 passed)

- [ ] **Step 7: Commit**

```bash
git add packages/ziro-core/src/ziro/llm/providers/anthropic/ tests/test_anthropic_scaffold.py
git commit -m "feat(llm): inert anthropic reference scaffold (unregistered, WIRE HERE markers)"
```

---

### Task 10: Full verification + docs

**Files:**
- Modify: `CLAUDE.md` (the "LLM Adapter & Provider Abstraction" section)

**Interfaces:** none (verification + docs).

- [ ] **Step 1: Run the full LLM + consumer test surface**

Run:
```bash
uv run pytest tests/test_llm_models.py tests/test_llm_connection.py \
  tests/test_openrouter_capabilities.py tests/test_llm_capabilities.py \
  tests/test_llm_factory.py tests/test_llm_adapter.py tests/test_openrouter_catalog.py \
  tests/test_config.py tests/test_compaction.py tests/test_multimodal.py \
  tests/test_anthropic_scaffold.py tests/test_startup_perf.py tests/test_thinking.py -v
```
Expected: PASS (all). These are every test that imports/patches the LLM layer.

- [ ] **Step 2: Run the whole suite to catch stragglers**

Run: `uv run pytest -q`
Expected: PASS (no regressions). If `tests/test_tui.py` fails on `ziro.llm.openrouter_catalog.list_model_ids` patching, confirm the client module is unchanged (it must be) — the patch target is still valid.

- [ ] **Step 3: Type check**

Run (from `packages/ziro-core/`): `uv run mypy .`
Expected: no new errors introduced by the new modules. Fix any type errors in the new files inline.

- [ ] **Step 4: Update CLAUDE.md**

In `CLAUDE.md`, in the "### LLM Adapter & Provider Abstraction" section, add a paragraph after the existing bullets describing the new layout:

```markdown
- **Provider registry (2026-07-07)** — providers now live in per-provider folders
  `app/llm/providers/<name>/` (`adapter.py` + `catalog.py`), bundled into a
  `ProviderSpec` (`app/llm/models.py`: `Connection`, `GenParams`,
  `ConnectionResolver`, `CapabilitySource`, `ProviderSpec`). `app/llm/registry.py`
  holds the one `_PROVIDERS` dict (`name → ProviderSpec`) and `build_adapter`,
  which resolves connection from the provider's own `ConnectionResolver`
  (`app/llm/connection.py`) — so `core/config.py` no longer hardcodes any
  OpenRouter connection detail. `app/llm/capabilities.py` is the provider-neutral
  capability facade (`list_models` + `get_context_length` /
  `get_max_completion_tokens` / `supports_parameter` / `supports_multimodal`, each
  `(…, provider=None)`) that compaction + attachments + the TUI model pickers call
  instead of importing a provider module; `provider=None` → default (`openrouter`)
  → byte-identical to before. **Live source of truth:** each provider's
  `CapabilitySource` reads from that provider's own authoritative source
  (OpenRouter `/models`, Anthropic `/v1/models`, …), TTL-cached, so new
  models/capabilities propagate automatically — a static value is a documented
  last resort only for a datum a provider's API doesn't expose. The low-level
  `app/llm/openrouter_catalog.py` `/models` client stays put (the provider folder's
  `catalog.py` wraps it); `app/llm/factory.py` + `app/llm/openrouter_adapter.py`
  remain as deprecated re-export shims. An inert `app/llm/providers/anthropic/`
  scaffold (unregistered, `stub=True`, `WIRE HERE` live-fetch markers) is the
  copy-me template for the next native provider. See
  `docs/superpowers/specs/2026-07-07-llm-provider-registry-design.md`.
```

- [ ] **Step 5: Commit**

```bash
git add CLAUDE.md
git commit -m "docs: CLAUDE.md describes the LLM provider registry + capability facade"
```

---

## Self-Review

**Spec coverage** — every spec section maps to a task:
- Normalized interfaces (`models.py`) → Task 1
- OpenRouter `CapabilitySource` wrapper → Task 2
- Connection resolver → Task 3
- Adapter move + `build()` generalization → Task 4
- Registry + provider descriptor + `config.py` slim-down → Task 5
- Capability facade (incl. `list_models`) + TUI model pickers → the provider's own live source → Task 6
- Live-source-of-truth principle (`CapabilitySource.list_models()` sourced live per provider; static values only for API-absent data) → Tasks 1 (protocol), 2 (OpenRouter → `/models`), 9 (anthropic `# WIRE HERE` `/v1/models` + documented fallback)
- Consumers thread `provider` (compaction) → Task 7
- Consumers thread `provider` (attachments) → Task 8
- Inert anthropic scaffold → Task 9
- Back-compat shims → Tasks 4 (`openrouter_adapter.py`) + 5 (`factory.py`); catalog client unchanged (kept in place)
- Testing (reuse-unchanged + monkeypatch-arity touch + updated helpers + new tests) → distributed across tasks, verified whole in Task 10
- Docs → Task 10

**Type consistency** — `build(*, model, connection, params, retry_cfg)` is identical in `OpenrouterAdapter` (Task 4), `AnthropicAdapter` (Task 9), and every caller (`factory` Task 4, `registry` Task 5). `Connection`/`GenParams`/`ProviderSpec`/`CapabilitySource`/`ConnectionResolver` (Task 1) are used with the same field/method names throughout. The facade signature `(model, provider=None)` (and `supports_parameter(model, provider, parameter)`) matches the window/attachments call sites in Tasks 7-8. `resolve_output_budget(model, cfg, provider=None)` matches every caller updated in Task 7.

**Placeholder scan** — no TBD/TODO; every code step shows complete code; the `# WIRE HERE` markers in Task 9 are intentional deliverables (the user asked for an inert, commented reference), not plan placeholders.
