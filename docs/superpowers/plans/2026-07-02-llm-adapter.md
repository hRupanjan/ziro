# Centralized LLM Adapter Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every LLM call in the codebase goes through a single `LLMAdapter` interface, implemented by `OpenrouterAdapter`, with the provider switchable per-agent via `meta.yaml`.

**Architecture:** New `app/llm/` package holds the `LLMAdapter` ABC, `OpenrouterAdapter` (wraps `ChatOpenAI` — bind_tools/streaming/retry stay LangChain-native so LangGraph is unaffected), a provider registry (`factory.py`), and the relocated OpenRouter model catalog (`openrouter_catalog.py`, formerly `app/core/model_specs.py`). `app/core/config.py`'s existing factory functions (`get_llm`, `get_agent_llm`, `get_summary_llm`, `get_reflection_llm`) become thin wrappers that build adapters instead of raw `ChatOpenAI`; every other call site is unaffected because they already treat the return value opaquely.

**Tech Stack:** Python 3.12, LangChain / LangChain-OpenAI (`ChatOpenAI`), LangGraph, pydantic, pytest (plain `async def` tests run via the repo's `conftest.py` hook — no `pytest-asyncio` marker needed).

## Global Constraints

- No new runtime dependency — everything is built on `langchain_core` / `langchain_openai`, already in the project.
- `retry_cfg` default (when a caller passes none) is `RetryConfig()` (enabled, `max_attempts=3`) — retry is ON by default everywhere an adapter is built, not opt-in.
- `provider` default (when a caller passes none / `None`) is `"openrouter"` — unknown provider strings raise `ValueError` at build time (fail fast, no silent fallback).
- Lazy (function-local) imports for `ChatOpenAI` and `openrouter_catalog.supports_parameter` inside `OpenrouterAdapter.build()` are required, not stylistic — existing tests (`tests/test_thinking.py`) monkeypatch `langchain_openai.ChatOpenAI` and the catalog's `supports_parameter` at their **source module**, which only works if the importing function re-resolves the name on every call (the same pattern `app/core/config.py` already uses).
- `mypy .` must stay green (repo convention — see `CLAUDE.md`).
- Spec: `docs/superpowers/specs/2026-07-02-llm-adapter-design.md`.

---

### Task 1: `LLMAdapter` ABC

**Files:**
- Create: `app/llm/__init__.py`
- Create: `app/llm/adapter.py`
- Test: `tests/test_llm_adapter.py`

**Interfaces:**
- Produces: `app.llm.adapter.LLMAdapter` — ABC with abstract members `invoke(messages, config=None) -> BaseMessage`, `ainvoke(messages, config=None) -> BaseMessage`, `stream(messages, config=None) -> Iterator[BaseMessageChunk]`, `astream(messages, config=None) -> AsyncIterator[BaseMessageChunk]`, `bind_tools(tools: list[BaseTool]) -> LLMAdapter`, property `model -> str`, `context_window() -> int | None`, `max_output_tokens() -> int | None`, `supports(parameter: str) -> bool | None`, classmethod `build(*, model, api_key, base_url, headers=None, max_tokens=None, reasoning_effort=None, temperature=None, retry_cfg=None) -> LLMAdapter`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_llm_adapter.py`:

```python
"""Tests for the LLMAdapter interface and its OpenrouterAdapter implementation.

Split across this plan's tasks: this file starts with the ABC contract (Task 1)
and grows OpenrouterAdapter-specific tests (Task 3).
"""

from __future__ import annotations

import pytest


def test_llm_adapter_cannot_be_instantiated_directly():
    from app.llm.adapter import LLMAdapter

    with pytest.raises(TypeError):
        LLMAdapter()  # type: ignore[abstract]


def test_llm_adapter_declares_expected_abstract_surface():
    from app.llm.adapter import LLMAdapter

    expected = {
        "invoke", "ainvoke", "stream", "astream", "bind_tools",
        "model", "context_window", "max_output_tokens", "supports", "build",
    }
    assert expected <= LLMAdapter.__abstractmethods__
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_llm_adapter.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.llm'`

- [ ] **Step 3: Write the implementation**

Create `app/llm/__init__.py`:

```python
"""Centralized LLM adapter layer — every LLM call in the codebase goes through
``LLMAdapter`` (see ``app.llm.adapter``); ``OpenrouterAdapter`` is the concrete,
currently-only implementation.
"""
```

Create `app/llm/adapter.py`:

```python
"""LLMAdapter: the interface every LLM call in the codebase goes through.

Wraps a LangChain-compatible ``Runnable`` internally so ``bind_tools``,
per-token streaming, and Langfuse tracing keep working with LangGraph
unchanged — callers never touch the underlying provider SDK directly.
``config`` passthrough on every method is load-bearing: LangGraph's
``stream_mode="messages"`` token streaming and the Langfuse callback handler
both depend on the ``RunnableConfig`` reaching the underlying chat model.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Iterator

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, BaseMessageChunk
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool

from app.core.retry import RetryConfig


class LLMAdapter(ABC):
    """Provider-agnostic chat-model interface."""

    @abstractmethod
    def invoke(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> BaseMessage:
        """Run one turn, blocking, and return the final message."""

    @abstractmethod
    async def ainvoke(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> BaseMessage:
        """Async counterpart to ``invoke``."""

    @abstractmethod
    def stream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> Iterator[BaseMessageChunk]:
        """Yield the reply token-by-token (sync)."""

    @abstractmethod
    def astream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> AsyncIterator[BaseMessageChunk]:
        """Yield the reply token-by-token (async)."""

    @abstractmethod
    def bind_tools(self, tools: list[BaseTool]) -> "LLMAdapter":
        """Return a NEW adapter instance with ``tools`` bound (immutable)."""

    @property
    @abstractmethod
    def model(self) -> str:
        """The resolved model id this adapter is configured for."""

    @abstractmethod
    def context_window(self) -> int | None:
        """The model's context window in tokens, or ``None`` if unknown."""

    @abstractmethod
    def max_output_tokens(self) -> int | None:
        """The model's hard reply-length ceiling, or ``None`` if unknown."""

    @abstractmethod
    def supports(self, parameter: str) -> bool | None:
        """Whether the model accepts request ``parameter`` (``None`` = unknown)."""

    @classmethod
    @abstractmethod
    def build(
        cls,
        *,
        model: str,
        api_key: str,
        base_url: str,
        headers: dict[str, str] | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        temperature: float | None = None,
        retry_cfg: RetryConfig | None = None,
    ) -> "LLMAdapter":
        """Construct an adapter from raw provider connection parameters."""
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_llm_adapter.py -v`
Expected: PASS (2 tests)

- [ ] **Step 5: Commit**

```bash
git add app/llm/__init__.py app/llm/adapter.py tests/test_llm_adapter.py
git commit -m "feat: add LLMAdapter ABC (app/llm)"
```

---

### Task 2: Relocate the OpenRouter model catalog

**Files:**
- Create: `app/llm/openrouter_catalog.py`
- Delete: `app/core/model_specs.py`
- Modify: `app/compaction/window.py:37,73`
- Modify: `app/io/attachments.py:23`
- Modify: `app/commands/builtins.py:214`
- Modify: `app/tui/app.py:193`
- Modify: `app/core/config.py:413` (import path only — the function body is rewritten in Task 5)
- Delete: `tests/test_model_specs.py`
- Create: `tests/test_openrouter_catalog.py`
- Modify: `tests/test_startup_perf.py`
- Modify: `tests/test_multimodal.py`
- Modify: `tests/test_compaction.py`
- Modify: `tests/test_thinking.py`

**Interfaces:**
- Produces: `app.llm.openrouter_catalog` — same public surface as the old `app.core.model_specs` (`ModelSpec`, `get_context_length`, `get_max_completion_tokens`, `supports_parameter`, `supports_multimodal`, `list_model_ids`, `get_model_spec`, `reset_cache`), byte-identical logic, new import path only.

This is a pure move: content is unchanged, only the module path changes. No behavior changes in this task.

- [ ] **Step 1: Create the relocated module**

Read `app/core/model_specs.py` and write its exact content to `app/llm/openrouter_catalog.py` (same docstring, same code — only the file path changes; the file's own lazy `from app.core.config import OPENROUTER_BASE_URL` import inside `_fetch_catalog()` stays valid since `app.core.config` is untouched by this task).

- [ ] **Step 2: Delete the old module**

```bash
git rm app/core/model_specs.py
```

- [ ] **Step 3: Fix the 5 production import sites**

`app/compaction/window.py:37`:
```python
    from app.core.model_specs import get_context_length
```
→
```python
    from app.llm.openrouter_catalog import get_context_length
```

`app/compaction/window.py:73`:
```python
    from app.core.model_specs import get_max_completion_tokens
```
→
```python
    from app.llm.openrouter_catalog import get_max_completion_tokens
```

`app/io/attachments.py:23`:
```python
from app.core.model_specs import supports_multimodal
```
→
```python
from app.llm.openrouter_catalog import supports_multimodal
```

`app/commands/builtins.py:214`:
```python
    from app.core.model_specs import supports_parameter
```
→
```python
    from app.llm.openrouter_catalog import supports_parameter
```

`app/tui/app.py:193`:
```python
        from app.core.model_specs import list_model_ids
```
→
```python
        from app.llm.openrouter_catalog import list_model_ids
```

`app/core/config.py:413` (inside `get_llm`, unchanged otherwise — Task 5 rewrites the rest of this function):
```python
    from app.core.model_specs import supports_parameter
```
→
```python
    from app.llm.openrouter_catalog import supports_parameter
```

- [ ] **Step 4: Split `tests/test_model_specs.py`**

Delete `tests/test_model_specs.py`. Create `tests/test_openrouter_catalog.py` with only the catalog/parsing/accessor tests (the `get_llm` parameter-gating tests move to `tests/test_config.py` in Task 5, since after this task `get_llm` still builds a raw `ChatOpenAI` and Task 5 is what changes that):

```python
"""Tests for OpenRouter model-capability lookup (relocated from
app/core/model_specs.py — see docs/superpowers/specs/2026-07-02-llm-adapter-design.md)."""

import pytest

from app.llm import openrouter_catalog as ms
from app.llm.openrouter_catalog import ModelSpec


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    # Never touch the network: each test seeds its own catalog.
    monkeypatch.setattr(ms, "_CATALOG", {})


def _seed(monkeypatch, catalog):
    monkeypatch.setattr(ms, "_CATALOG", catalog)


# --------------------------------------------------------------------------- #
# _parse_entry
# --------------------------------------------------------------------------- #
def test_parse_entry_prefers_top_provider_fields():
    entry = {
        "id": "vendor/model",
        "context_length": 1_000_000,
        "top_provider": {"context_length": 200_000, "max_completion_tokens": 8192},
        "supported_parameters": ["max_tokens", "reasoning", "tools"],
    }
    spec = ms._parse_entry(entry)
    assert spec.id == "vendor/model"
    assert spec.context_length == 200_000
    assert spec.max_completion_tokens == 8192
    assert "reasoning" in spec.supported_parameters


def test_parse_entry_falls_back_to_top_level_context():
    entry = {"id": "m", "context_length": 32000, "top_provider": {}}
    spec = ms._parse_entry(entry)
    assert spec.context_length == 32000
    assert spec.max_completion_tokens is None
    assert spec.supported_parameters == frozenset()


def test_parse_entry_rejects_missing_id():
    assert ms._parse_entry({"context_length": 100}) is None


def test_parse_entry_ignores_nonpositive_ints():
    entry = {"id": "m", "context_length": 0, "top_provider": {"max_completion_tokens": -5}}
    spec = ms._parse_entry(entry)
    assert spec.context_length is None
    assert spec.max_completion_tokens is None


# --------------------------------------------------------------------------- #
# accessors
# --------------------------------------------------------------------------- #
def test_accessors(monkeypatch):
    _seed(monkeypatch, {"m": ModelSpec("m", 128000, 4096, frozenset({"max_tokens"}))})
    assert ms.get_context_length("m") == 128000
    assert ms.get_max_completion_tokens("m") == 4096
    assert ms.supports_parameter("m", "max_tokens") is True
    assert ms.supports_parameter("m", "reasoning") is False


def test_accessors_unknown_model_is_none(monkeypatch):
    assert ms.get_context_length("ghost") is None
    assert ms.get_max_completion_tokens("ghost") is None
    assert ms.supports_parameter("ghost", "max_tokens") is None


def test_get_model_spec_none_input():
    assert ms.get_model_spec(None) is None
```

- [ ] **Step 5: Fix the remaining test files' import paths**

`tests/test_startup_perf.py` — replace every occurrence of the exact string `from app.core import model_specs as ms` with `from app.llm import openrouter_catalog as ms` (approximately 8-9 occurrences — count precisely with a grep before editing, do not rely on this plan's estimate; use `replace_all`), and `from app.core.model_specs import ModelSpec` with `from app.llm.openrouter_catalog import ModelSpec` (1 occurrence, line 395).

`tests/test_multimodal.py` — replace `from app.core import model_specs` with `from app.llm import openrouter_catalog as model_specs` (approximately 4-5 occurrences — count precisely with a grep before editing, do not rely on this plan's estimate; `replace_all` — the alias keeps every existing `model_specs.xxx` call in the file working unchanged), and `from app.core.model_specs import ModelSpec` with `from app.llm.openrouter_catalog import ModelSpec` (`replace_all`).

`tests/test_compaction.py` — replace `from app.core import model_specs as model_specs_mod` with `from app.llm import openrouter_catalog as model_specs_mod` (line 23), and `from app.core.model_specs import ModelSpec` with `from app.llm.openrouter_catalog import ModelSpec` (line 24).

`tests/test_thinking.py` — replace every occurrence of the exact string `import app.core.model_specs as ms` with `import app.llm.openrouter_catalog as ms` (3 occurrences — the `_patch_supports` helper at line 53, and the two `_think`-handler tests at lines 415 and 440 — `replace_all` is safe, all three uses are this exact pattern).

- [ ] **Step 6: Run the affected tests**

Run: `uv run pytest tests/test_openrouter_catalog.py tests/test_startup_perf.py tests/test_multimodal.py tests/test_compaction.py tests/test_thinking.py -v`
Expected: PASS. (`test_thinking.py`'s `test_get_llm_*`/`test_get_agent_llm_*` tests are still exercising the OLD `get_llm` body at this point — Task 5 changes that; they must still pass here since Step 3 only changed an import path, not behavior.)

- [ ] **Step 7: Commit**

```bash
git add app/llm/openrouter_catalog.py app/compaction/window.py app/io/attachments.py \
        app/commands/builtins.py app/tui/app.py app/core/config.py \
        tests/test_openrouter_catalog.py tests/test_startup_perf.py \
        tests/test_multimodal.py tests/test_compaction.py tests/test_thinking.py
git rm app/core/model_specs.py tests/test_model_specs.py
git commit -m "refactor: relocate OpenRouter model catalog to app/llm/openrouter_catalog"
```

---

### Task 3: `OpenrouterAdapter`

**Files:**
- Create: `app/llm/openrouter_adapter.py`
- Test: `tests/test_llm_adapter.py` (append)

**Interfaces:**
- Consumes: `app.llm.adapter.LLMAdapter` (Task 1), `app.llm.openrouter_catalog.{supports_parameter,get_context_length,get_max_completion_tokens}` (Task 2), `app.core.retry.{RetryConfig,apply_retry}` (existing).
- Produces: `app.llm.openrouter_adapter.OpenrouterAdapter(LLMAdapter)` — constructor `OpenrouterAdapter(chat_model: ChatOpenAI, retry_cfg: RetryConfig | None = None)`; classmethod `build(...)` (matches the ABC signature); properties `model`, `chat_model` (raw `ChatOpenAI`, escape hatch for introspection/tests), `runnable` (the retry-wrapped Runnable actually used).

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_llm_adapter.py`:

```python
# =========================================================================== #
# OpenrouterAdapter
# =========================================================================== #
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

from app.core.retry import RetryConfig


def test_openrouter_adapter_is_an_llm_adapter():
    from app.llm.adapter import LLMAdapter
    from app.llm.openrouter_adapter import OpenrouterAdapter

    assert issubclass(OpenrouterAdapter, LLMAdapter)


def _build(retry_cfg=None, **kw):
    from app.llm.openrouter_adapter import OpenrouterAdapter

    kw.setdefault("model", "test/model")
    kw.setdefault("api_key", "test-key")
    kw.setdefault("base_url", "https://example.invalid/v1")
    return OpenrouterAdapter.build(retry_cfg=retry_cfg, **kw)


def test_build_returns_openrouter_adapter():
    from app.llm.openrouter_adapter import OpenrouterAdapter

    adapter = _build(retry_cfg=RetryConfig(max_attempts=1))
    assert isinstance(adapter, OpenrouterAdapter)
    assert isinstance(adapter.chat_model, ChatOpenAI)
    assert adapter.model == "test/model"


def test_build_no_retry_wrap_when_disabled():
    adapter = _build(retry_cfg=RetryConfig(enabled=False))
    assert adapter.runnable is adapter.chat_model


def test_build_wraps_runnable_when_retry_enabled():
    adapter = _build(retry_cfg=RetryConfig(max_attempts=3))
    assert adapter.runnable is not adapter.chat_model


def test_build_defaults_retry_to_enabled():
    """No retry_cfg passed → RetryConfig() default (enabled), not silently off."""
    adapter = _build()
    assert adapter.runnable is not adapter.chat_model


def test_invoke_forwards_to_runnable_and_config(monkeypatch):
    adapter = _build(retry_cfg=RetryConfig(enabled=False))
    captured = {}

    def fake_invoke(self, messages, config=None, **kwargs):
        captured["messages"] = messages
        captured["config"] = config
        return AIMessage(content="hi")

    monkeypatch.setattr(ChatOpenAI, "invoke", fake_invoke)
    cfg = {"configurable": {"thread_id": "t1"}}
    result = adapter.invoke("hello", config=cfg)

    assert result.content == "hi"
    assert captured["messages"] == "hello"
    assert captured["config"] == cfg


async def test_ainvoke_forwards_to_runnable(monkeypatch):
    adapter = _build(retry_cfg=RetryConfig(enabled=False))

    async def fake_ainvoke(self, messages, config=None, **kwargs):
        return AIMessage(content="async-hi")

    monkeypatch.setattr(ChatOpenAI, "ainvoke", fake_ainvoke)
    result = await adapter.ainvoke("hello")
    assert result.content == "async-hi"


def test_stream_yields_chunks(monkeypatch):
    adapter = _build(retry_cfg=RetryConfig(enabled=False))

    def fake_stream(self, messages, config=None, **kwargs):
        yield AIMessageChunk(content="a")
        yield AIMessageChunk(content="b")

    monkeypatch.setattr(ChatOpenAI, "stream", fake_stream)
    chunks = list(adapter.stream("hello"))
    assert [c.content for c in chunks] == ["a", "b"]


async def test_astream_yields_chunks(monkeypatch):
    adapter = _build(retry_cfg=RetryConfig(enabled=False))

    async def fake_astream(self, messages, config=None, **kwargs):
        yield AIMessageChunk(content="x")
        yield AIMessageChunk(content="y")

    monkeypatch.setattr(ChatOpenAI, "astream", fake_astream)
    chunks = [c async for c in adapter.astream("hello")]
    assert [c.content for c in chunks] == ["x", "y"]


@tool
def _demo_tool(query: str) -> str:
    """A demo tool for bind_tools tests."""
    return "result"


def test_bind_tools_returns_new_instance_with_tools_bound():
    from app.llm.openrouter_adapter import OpenrouterAdapter

    adapter = _build(retry_cfg=RetryConfig(enabled=False))
    bound = adapter.bind_tools([_demo_tool])
    assert isinstance(bound, OpenrouterAdapter)
    assert bound is not adapter
    bound_names = {t["function"]["name"] for t in bound.runnable.kwargs["tools"]}
    assert bound_names == {"_demo_tool"}


def test_bind_tools_reapplies_retry_policy():
    adapter = _build(retry_cfg=RetryConfig(max_attempts=3))
    bound = adapter.bind_tools([_demo_tool])
    assert bound.runnable is not bound.chat_model


def test_context_window_and_max_output_tokens_from_catalog(monkeypatch):
    import app.llm.openrouter_catalog as catalog
    from app.llm.openrouter_catalog import ModelSpec

    monkeypatch.setattr(
        catalog, "_CATALOG",
        {"test/model": ModelSpec("test/model", 128000, 8192, frozenset({"max_tokens"}))},
    )
    adapter = _build(retry_cfg=RetryConfig(enabled=False))
    assert adapter.context_window() == 128000
    assert adapter.max_output_tokens() == 8192
    assert adapter.supports("max_tokens") is True
    assert adapter.supports("reasoning") is False


def test_context_window_unknown_model_is_none(monkeypatch):
    import app.llm.openrouter_catalog as catalog

    monkeypatch.setattr(catalog, "_CATALOG", {})
    adapter = _build(retry_cfg=RetryConfig(enabled=False))
    assert adapter.context_window() is None
    assert adapter.max_output_tokens() is None
    assert adapter.supports("max_tokens") is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_llm_adapter.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.llm.openrouter_adapter'`

- [ ] **Step 3: Write the implementation**

Create `app/llm/openrouter_adapter.py`:

```python
"""OpenrouterAdapter: the LLMAdapter implementation backed by OpenRouter via
langchain-openai's ChatOpenAI."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, BaseMessageChunk
from langchain_core.runnables import Runnable, RunnableConfig
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from app.core.retry import RetryConfig, apply_retry
from app.llm.adapter import LLMAdapter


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
        api_key: str,
        base_url: str,
        headers: dict[str, str] | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        temperature: float | None = None,
        retry_cfg: RetryConfig | None = None,
    ) -> "OpenrouterAdapter":
        """Construct the underlying ``ChatOpenAI`` with OpenRouter-catalog-gated
        kwargs, then wrap it. Mirrors the pre-adapter ``get_llm()`` kwargs logic:
        ``max_tokens``/``reasoning`` are sent only when the model's OpenRouter
        catalog entry advertises support (or the catalog is unavailable, in which
        case we stay permissive).

        ``ChatOpenAI`` and ``supports_parameter`` are imported here (not at module
        top) so tests can monkeypatch them at their source module on every call —
        mirrors the pre-adapter ``app.core.config.get_llm`` pattern exactly.
        """
        from langchain_openai import ChatOpenAI as _ChatOpenAI

        from app.llm.openrouter_catalog import supports_parameter

        kwargs: dict = {}
        if max_tokens and supports_parameter(model, "max_tokens") is not False:
            kwargs["max_completion_tokens"] = max_tokens
        effort = (reasoning_effort or "").strip().lower()
        if effort == "off":
            effort = ""
        if effort and supports_parameter(model, "reasoning") is not False:
            kwargs["extra_body"] = {"reasoning": {"effort": effort}}
        if temperature is not None:
            kwargs["temperature"] = temperature

        chat_model = _ChatOpenAI(
            model=model,
            api_key=SecretStr(api_key),
            base_url=base_url,
            default_headers=headers or {},
            **kwargs,
        )
        return cls(chat_model, retry_cfg)

    @property
    def model(self) -> str:
        return self._chat_model.model_name

    @property
    def chat_model(self) -> ChatOpenAI:
        """Escape hatch to the raw, un-retried ``ChatOpenAI`` — for introspection
        and tests. Application code should use ``invoke``/``stream`` instead."""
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
        from app.llm.openrouter_catalog import get_context_length

        return get_context_length(self.model)

    def max_output_tokens(self) -> int | None:
        from app.llm.openrouter_catalog import get_max_completion_tokens

        return get_max_completion_tokens(self.model)

    def supports(self, parameter: str) -> bool | None:
        from app.llm.openrouter_catalog import supports_parameter

        return supports_parameter(self.model, parameter)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_llm_adapter.py -v`
Expected: PASS (all tests in the file)

- [ ] **Step 5: Run mypy on the new module**

Run: `uv run mypy app/llm/`
Expected: no errors. Fix any type issues (e.g. `Runnable` generic parameters) before proceeding.

- [ ] **Step 6: Commit**

```bash
git add app/llm/openrouter_adapter.py tests/test_llm_adapter.py
git commit -m "feat: add OpenrouterAdapter"
```

---

### Task 4: Provider registry (`app/llm/factory.py`)

**Files:**
- Create: `app/llm/factory.py`
- Test: `tests/test_llm_factory.py`

**Interfaces:**
- Consumes: `app.llm.adapter.LLMAdapter`, `app.llm.openrouter_adapter.OpenrouterAdapter` (Task 3), `app.core.retry.RetryConfig`.
- Produces: `app.llm.factory.build_adapter(provider: str | None, *, model, api_key, base_url, headers=None, max_tokens=None, reasoning_effort=None, temperature=None, retry_cfg=None) -> LLMAdapter`; `app.llm.factory.DEFAULT_PROVIDER = "openrouter"`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_llm_factory.py`:

```python
"""Tests for the LLM provider registry."""

from __future__ import annotations

import pytest


def _kwargs(**over):
    kw = dict(model="m", api_key="k", base_url="https://example.invalid/v1")
    kw.update(over)
    return kw


def test_build_adapter_default_provider_is_openrouter():
    from app.llm.factory import build_adapter
    from app.llm.openrouter_adapter import OpenrouterAdapter

    adapter = build_adapter(None, **_kwargs())
    assert isinstance(adapter, OpenrouterAdapter)


def test_build_adapter_explicit_openrouter():
    from app.llm.factory import build_adapter
    from app.llm.openrouter_adapter import OpenrouterAdapter

    adapter = build_adapter("openrouter", **_kwargs())
    assert isinstance(adapter, OpenrouterAdapter)


def test_build_adapter_unknown_provider_raises():
    from app.llm.factory import build_adapter

    with pytest.raises(ValueError, match="Unknown LLM provider 'bogus'"):
        build_adapter("bogus", **_kwargs())


def test_build_adapter_threads_retry_cfg():
    from app.core.retry import RetryConfig
    from app.llm.factory import build_adapter

    adapter = build_adapter(None, retry_cfg=RetryConfig(enabled=False), **_kwargs())
    assert adapter.runnable is adapter.chat_model
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_llm_factory.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.llm.factory'`

- [ ] **Step 3: Write the implementation**

Create `app/llm/factory.py`:

```python
"""Provider registry: resolves a provider name to an LLMAdapter implementation."""

from __future__ import annotations

from app.core.retry import RetryConfig
from app.llm.adapter import LLMAdapter
from app.llm.openrouter_adapter import OpenrouterAdapter

DEFAULT_PROVIDER = "openrouter"

_ADAPTERS: dict[str, type[LLMAdapter]] = {
    "openrouter": OpenrouterAdapter,
}


def build_adapter(
    provider: str | None,
    *,
    model: str,
    api_key: str,
    base_url: str,
    headers: dict[str, str] | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
    temperature: float | None = None,
    retry_cfg: RetryConfig | None = None,
) -> LLMAdapter:
    """Build the adapter for ``provider`` (``None`` → ``DEFAULT_PROVIDER``).

    Unknown provider fails fast (``ValueError``) — no silent fallback to a
    different provider than the one requested.
    """
    resolved = provider or DEFAULT_PROVIDER
    cls = _ADAPTERS.get(resolved)
    if cls is None:
        raise ValueError(
            f"Unknown LLM provider '{resolved}'. Available: {sorted(_ADAPTERS)}"
        )
    return cls.build(
        model=model,
        api_key=api_key,
        base_url=base_url,
        headers=headers,
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
        temperature=temperature,
        retry_cfg=retry_cfg,
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_llm_factory.py -v`
Expected: PASS (4 tests)

- [ ] **Step 5: Commit**

```bash
git add app/llm/factory.py tests/test_llm_factory.py
git commit -m "feat: add LLM provider registry (app/llm/factory.py)"
```

---

### Task 5: `app/core/config.py` factory functions build adapters

**Files:**
- Modify: `app/core/config.py` (imports near top; `get_reflection_llm`, `get_summary_llm`, `get_llm`, `get_agent_llm`)
- Modify: `tests/test_config.py` (append)
- Modify: `tests/test_thinking.py` (`_FakeChatOpenAI`, `_FakeProfile`)

**Interfaces:**
- Consumes: `app.llm.factory.build_adapter` (Task 4).
- Produces: `get_llm`/`get_agent_llm`/`get_summary_llm`/`get_reflection_llm` now return `LLMAdapter` instances; new optional kwargs `retry_cfg: RetryConfig | None = None` and `provider: str | None = None` on `get_llm`/`get_summary_llm`/`get_reflection_llm` (`get_agent_llm`'s signature is unchanged — it resolves `retry_cfg`/`provider` internally from the `AgentProfile`).

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_config.py` (add `import pytest` to the file's existing imports at the top):

```python
@pytest.fixture(autouse=True)
def _reset_catalog(monkeypatch):
    """Every test below builds a real adapter; never hit the network for the
    OpenRouter model catalog — each test seeds what it needs."""
    import app.llm.openrouter_catalog as catalog

    monkeypatch.setattr(catalog, "_CATALOG", {})


def test_get_llm_returns_openrouter_adapter():
    import app.core.config as config
    from app.llm.openrouter_adapter import OpenrouterAdapter

    llm = config.get_llm("some/model")
    assert isinstance(llm, OpenrouterAdapter)
    assert llm.model == "some/model"


def test_get_llm_sets_max_tokens_when_supported(monkeypatch):
    import app.core.config as config
    import app.llm.openrouter_catalog as catalog
    from app.llm.openrouter_catalog import ModelSpec

    monkeypatch.setattr(
        catalog, "_CATALOG",
        {"m": ModelSpec("m", 128000, 8192, frozenset({"max_tokens"}))},
    )
    llm = config.get_llm("m", max_tokens=5000)
    assert llm.chat_model.max_tokens == 5000


def test_get_llm_drops_max_tokens_when_unsupported(monkeypatch):
    import app.core.config as config
    import app.llm.openrouter_catalog as catalog
    from app.llm.openrouter_catalog import ModelSpec

    monkeypatch.setattr(
        catalog, "_CATALOG",
        {"m": ModelSpec("m", 128000, None, frozenset({"tools"}))},
    )
    llm = config.get_llm("m", max_tokens=5000)
    assert llm.chat_model.max_tokens is None


def test_get_llm_unknown_provider_raises():
    import app.core.config as config

    with pytest.raises(ValueError, match="Unknown LLM provider"):
        config.get_llm("m", provider="bogus")


def test_get_agent_llm_uses_profile_retry_config():
    import app.core.config as config
    from app.compaction.models import CompactionConfig
    from app.core.retry import RetryConfig

    class _Prof:
        model = "m"
        reasoning_effort = None
        provider = None

        def load_compaction_config(self):
            return CompactionConfig()

        def load_retry_config(self):
            return RetryConfig(max_attempts=1)

    llm = config.get_agent_llm(_Prof())
    assert llm.runnable is llm.chat_model  # max_attempts=1 → apply_retry is identity
```

Also fix `tests/test_thinking.py` so the still-real `get_llm`/`get_agent_llm`/`get_summary_llm`/`get_reflection_llm` calls in that file keep working once these functions build a retry-wrapped adapter instead of a bare `ChatOpenAI`:

`_FakeChatOpenAI` (around line 32) — add a `with_retry` method so `apply_retry`'s default (`RetryConfig()`, enabled) doesn't blow up on the fake:

```python
class _FakeChatOpenAI:
    """Records the kwargs it was built with (so tests can assert extra_body)."""

    instances: list = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        _FakeChatOpenAI.instances.append(self)

    def with_retry(self, **kwargs):
        return self
```

`_FakeProfile` (around line 161) — add `load_retry_config` (the real `get_agent_llm` now calls it unconditionally):

```python
class _FakeProfile:
    def __init__(self, model=None, reasoning_effort=None):
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.provider = None

    def load_compaction_config(self):
        from app.compaction.models import CompactionConfig

        return CompactionConfig()

    def load_retry_config(self):
        from app.core.retry import RetryConfig

        return RetryConfig()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_config.py tests/test_thinking.py -v`
Expected: the new `test_config.py` tests FAIL (`get_llm` still returns a raw `ChatOpenAI` with no `.chat_model`/`.runnable`), and `test_thinking.py`'s `test_get_llm_*`/`test_get_agent_llm_*`/`test_get_summary_llm_*`/`test_get_reflection_llm_*` still PASS (unaffected until Step 3).

- [ ] **Step 3: Write the implementation**

In `app/core/config.py`, add the `TYPE_CHECKING` import (for the new `retry_cfg` type hint without a hard import):

```python
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import SecretStr

load_dotenv()
```
→
```python
import os
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from dotenv import load_dotenv
from pydantic import SecretStr

if TYPE_CHECKING:
    from app.core.retry import RetryConfig

load_dotenv()
```

Replace `get_reflection_llm`:

```python
def get_reflection_llm(cfg, model: str | None = None):
    """Clean, tool-free LLM for the memory reflection pass — mirrors ``get_summary_llm``.

    Must NOT be the agent's tool-bound LLM: a bound model can emit tool calls
    instead of JSON, and the reasoning-configured ``get_llm()`` adds latency the
    pass doesn't need. Model precedence: ``cfg.reflect_model`` → ``model`` (the
    agent's ``meta.yaml`` model) → ``OPENROUTER_MODEL``.
    """
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=cfg.reflect_model or model or OPENROUTER_MODEL,
        api_key=SecretStr(OPENROUTER_API_KEY),
        base_url=OPENROUTER_BASE_URL,
        max_completion_tokens=cfg.reflect_max_tokens,
        temperature=0.0,
        default_headers=OPENROUTER_HEADERS,
    )
```
→
```python
def get_reflection_llm(
    cfg,
    model: str | None = None,
    retry_cfg: "RetryConfig | None" = None,
    provider: str | None = None,
):
    """Clean, tool-free LLMAdapter for the memory reflection pass — mirrors
    ``get_summary_llm``.

    Must NOT be the agent's tool-bound LLM: a bound model can emit tool calls
    instead of JSON, and the reasoning-configured ``get_llm()`` adds latency the
    pass doesn't need — so ``reasoning_effort`` is never passed here. Model
    precedence: ``cfg.reflect_model`` → ``model`` (the agent's ``meta.yaml``
    model) → ``OPENROUTER_MODEL``.
    """
    from app.llm.factory import build_adapter

    return build_adapter(
        provider,
        model=cfg.reflect_model or model or OPENROUTER_MODEL,
        api_key=OPENROUTER_API_KEY,
        base_url=OPENROUTER_BASE_URL,
        headers=OPENROUTER_HEADERS,
        max_tokens=cfg.reflect_max_tokens,
        temperature=0.0,
        retry_cfg=retry_cfg,
    )
```

Replace `get_summary_llm`:

```python
def get_summary_llm(cfg, model: str | None = None):
    """Build a clean, tool-free chat model for running-summary generation.

    Must NOT be the agent's ``llm.bind_tools(...)`` instance — a bound LLM can
    emit tool calls instead of prose, and the reasoning-configured ``get_llm()``
    adds latency the summary doesn't need. So: no tools bound, reasoning off,
    ``max_tokens=cfg.summary_max_tokens``. Model precedence:
    ``cfg.summary_model`` → ``model`` (the agent's ``meta.yaml`` model) →
    ``OPENROUTER_MODEL``.
    """
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=cfg.summary_model or model or OPENROUTER_MODEL,
        api_key=SecretStr(OPENROUTER_API_KEY),
        base_url=OPENROUTER_BASE_URL,
        max_completion_tokens=cfg.summary_max_tokens,
        temperature=0.0,
        default_headers=OPENROUTER_HEADERS,
    )
```
→
```python
def get_summary_llm(
    cfg,
    model: str | None = None,
    retry_cfg: "RetryConfig | None" = None,
    provider: str | None = None,
):
    """Build a clean, tool-free LLMAdapter for running-summary generation.

    Must NOT be the agent's ``llm.bind_tools(...)`` instance — a bound LLM can
    emit tool calls instead of prose, and the reasoning-configured ``get_llm()``
    adds latency the summary doesn't need. So: no tools bound, reasoning off,
    ``max_tokens=cfg.summary_max_tokens``. Model precedence:
    ``cfg.summary_model`` → ``model`` (the agent's ``meta.yaml`` model) →
    ``OPENROUTER_MODEL``.
    """
    from app.llm.factory import build_adapter

    return build_adapter(
        provider,
        model=cfg.summary_model or model or OPENROUTER_MODEL,
        api_key=OPENROUTER_API_KEY,
        base_url=OPENROUTER_BASE_URL,
        headers=OPENROUTER_HEADERS,
        max_tokens=cfg.summary_max_tokens,
        temperature=0.0,
        retry_cfg=retry_cfg,
    )
```

Replace `get_llm`:

```python
def get_llm(
    model: str | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
):
    """Build the chat LLM.

    Args:
        model: OpenRouter model id to use. When None, falls back to the
            ``OPENROUTER_MODEL`` env var. Per-agent overrides come from each
            agent's ``meta.yaml`` ``model`` field (see ``AgentProfile.model``).
        max_tokens: hard cap on the reply, bounding output the same way the
            compaction budget reserves it. Resolved from the model's OpenRouter
            ``max_completion_tokens`` (see ``compaction.window.resolve_output_budget``)
            so a reasoning-heavy model can't silently consume its whole output
            allowance on thinking and return an empty message. ``None`` leaves
            the reply unbounded (provider default).
        reasoning_effort: per-build reasoning effort ("high"/"medium"/"low"/"off").
            When None, falls back to the ``OPENROUTER_REASONING_EFFORT`` env var.
            "off" (or "") disables reasoning for this build even if the env enables
            it. Sent only when the model advertises ``reasoning`` support (F15).

    Request params (``max_tokens``, ``reasoning``) are gated by the model's
    advertised ``supported_parameters``: we only send a param the model accepts,
    and stay permissive when the catalog is unavailable.
    """
    from langchain_openai import ChatOpenAI

    from app.llm.openrouter_catalog import supports_parameter

    resolved_model = model or OPENROUTER_MODEL

    kwargs: dict = {}
    # ``supports_parameter`` returns None when the model is unknown (offline /
    # catalog miss) — treat that as "permissive" so behaviour degrades to today's.
    if max_tokens and supports_parameter(resolved_model, "max_tokens") is not False:
        kwargs["max_completion_tokens"] = max_tokens

    # Reasoning: pass it through ``extra_body`` (OpenRouter's top-level ``reasoning``
    # field on the Chat Completions API) — NOT the ChatOpenAI ``reasoning=`` ctor
    # param. In langchain-openai >=1.x, setting ``reasoning=`` flips the client to
    # the OpenAI **Responses API**, which (when streamed, e.g. the TUI/astream path)
    # persists reasoning items into message ``content`` with ``status:in_progress``;
    # re-sending that history on the next turn is rejected as an invalid Responses
    # request (HTTP 400, the ``reasoning``/``summary`` errors). Staying on Chat
    # Completions keeps reasoning in ``reasoning_details``, which round-trips cleanly.
    # Effort precedence: explicit arg > env default. "off"/"" ⇒ omit reasoning (F15).
    effort = (
        reasoning_effort if reasoning_effort is not None else OPENROUTER_REASONING_EFFORT
    )
    effort = (effort or "").strip().lower()
    if effort == "off":
        effort = ""
    if effort and supports_parameter(resolved_model, "reasoning") is not False:
        kwargs["extra_body"] = {"reasoning": {"effort": effort}}

    # NOTE: retry is applied as the OUTERMOST layer on the *tool-bound* model in
    # ``make_agent_node`` (RunnableRetry has no ``bind_tools``, so it cannot wrap
    # here without breaking the bind at the call site). See app/core/retry.py.
    return ChatOpenAI(
        model=resolved_model,
        api_key=SecretStr(OPENROUTER_API_KEY),
        base_url=OPENROUTER_BASE_URL,
        default_headers=OPENROUTER_HEADERS,
        **kwargs,
    )
```
→
```python
def get_llm(
    model: str | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
    retry_cfg: "RetryConfig | None" = None,
    provider: str | None = None,
):
    """Build the chat LLMAdapter.

    Args:
        model: OpenRouter model id to use. When None, falls back to the
            ``OPENROUTER_MODEL`` env var. Per-agent overrides come from each
            agent's ``meta.yaml`` ``model`` field (see ``AgentProfile.model``).
        max_tokens: hard cap on the reply, bounding output the same way the
            compaction budget reserves it. Resolved from the model's OpenRouter
            ``max_completion_tokens`` (see ``compaction.window.resolve_output_budget``)
            so a reasoning-heavy model can't silently consume its whole output
            allowance on thinking and return an empty message. ``None`` leaves
            the reply unbounded (provider default).
        reasoning_effort: per-build reasoning effort ("high"/"medium"/"low"/"off").
            When None, falls back to the ``OPENROUTER_REASONING_EFFORT`` env var.
            "off" (or "") disables reasoning for this build even if the env enables
            it. Sent only when the model advertises ``reasoning`` support (F15).
        retry_cfg: transport retry policy. ``None`` → ``RetryConfig()`` defaults
            (retry ON) — every adapter call is retried unless explicitly disabled.
        provider: LLM provider id (``app.llm.factory``'s registry). ``None`` →
            ``"openrouter"``.

    Request params (``max_tokens``, ``reasoning``) are gated by the model's
    advertised ``supported_parameters``: we only send a param the model accepts,
    and stay permissive when the catalog is unavailable. That gating, and the
    actual ``ChatOpenAI`` construction + retry wrap, now live in
    ``OpenrouterAdapter.build()`` — this function only resolves env-fallback
    precedence (model, reasoning effort) before delegating.
    """
    from app.llm.factory import build_adapter

    resolved_model = model or OPENROUTER_MODEL
    effort = (
        reasoning_effort if reasoning_effort is not None else OPENROUTER_REASONING_EFFORT
    )
    return build_adapter(
        provider,
        model=resolved_model,
        api_key=OPENROUTER_API_KEY,
        base_url=OPENROUTER_BASE_URL,
        headers=OPENROUTER_HEADERS,
        max_tokens=max_tokens,
        reasoning_effort=effort,
        retry_cfg=retry_cfg,
    )
```

Replace `get_agent_llm`:

```python
def get_agent_llm(profile, reasoning_effort: str | None = None):
    """Build the chat LLM for an ``AgentProfile`` with a model-aware output cap.

    Resolves the reply budget from the agent's compaction policy + the model's
    OpenRouter ``max_completion_tokens`` (the same number compaction reserves out
    of the input budget) and binds it as ``max_tokens`` — keeping reserved and
    usable output in lock-step so a turn always has room to answer.

    ``reasoning_effort`` (F15): a live override of the effort. Precedence is
    explicit override > the agent's ``meta.yaml`` default > env (handled in
    ``get_llm``). ``None`` reproduces the agent's pinned default (or env).
    """
    from app.compaction.window import resolve_output_budget

    cfg = profile.load_compaction_config()
    max_out = resolve_output_budget(profile.model or OPENROUTER_MODEL, cfg)
    effort = (
        reasoning_effort if reasoning_effort is not None
        else getattr(profile, "reasoning_effort", None)
    )
    return get_llm(profile.model, max_tokens=max_out, reasoning_effort=effort)
```
→
```python
def get_agent_llm(profile, reasoning_effort: str | None = None):
    """Build the chat LLMAdapter for an ``AgentProfile`` with a model-aware output
    cap, the agent's retry policy, and the agent's LLM provider.

    Resolves the reply budget from the agent's compaction policy + the model's
    OpenRouter ``max_completion_tokens`` (the same number compaction reserves out
    of the input budget) and binds it as ``max_tokens`` — keeping reserved and
    usable output in lock-step so a turn always has room to answer.

    ``reasoning_effort`` (F15): a live override of the effort. Precedence is
    explicit override > the agent's ``meta.yaml`` default > env (handled in
    ``get_llm``). ``None`` reproduces the agent's pinned default (or env).
    """
    from app.compaction.window import resolve_output_budget

    cfg = profile.load_compaction_config()
    max_out = resolve_output_budget(profile.model or OPENROUTER_MODEL, cfg)
    effort = (
        reasoning_effort if reasoning_effort is not None
        else getattr(profile, "reasoning_effort", None)
    )
    return get_llm(
        profile.model,
        max_tokens=max_out,
        reasoning_effort=effort,
        retry_cfg=profile.load_retry_config(),
        provider=getattr(profile, "provider", None),
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_config.py tests/test_thinking.py -v`
Expected: PASS (all tests in both files)

- [ ] **Step 5: Run mypy**

Run: `uv run mypy app/core/config.py`
Expected: no errors.

- [ ] **Step 6: Commit**

```bash
git add app/core/config.py tests/test_config.py tests/test_thinking.py
git commit -m "refactor: app.core.config LLM factory functions build LLMAdapter instances"
```

---

### Task 6: `app/graph/nodes.py` — drop the now-redundant manual retry wrap

**Files:**
- Modify: `app/graph/nodes.py:92-96,151`

**Interfaces:**
- Consumes: `llm` parameter to `make_agent_node` is now always an `LLMAdapter` (already retry-wrapped at construction — see Task 5).

- [ ] **Step 1: Confirm the existing test still describes the desired behavior**

`tests/test_nodes.py`'s `_make_node`/`test_agent_node_binds_active_tools` already model `llm` as a duck-typed object exposing `.bind_tools(...)` returning itself and `.invoke(...)` — this is exactly the adapter shape, no test changes needed. Run the current (pre-change) suite to confirm the baseline is green:

Run: `uv run pytest tests/test_nodes.py -v`
Expected: PASS (baseline, before this task's edit)

- [ ] **Step 2: Remove the manual retry wrap**

In `app/graph/nodes.py`, remove:

```python
    # Transport retry policy, resolved once at build. Applied as the outermost
    # layer on the tool-bound model below (RunnableRetry has no bind_tools).
    from app.core.retry import apply_retry

    _retry_cfg = profile.load_retry_config()

```

(the blank line after `_retry_cfg = profile.load_retry_config()` is part of this deletion — remove the whole 6-line block including its trailing blank line).

Replace:

```python
        # Bind tools, then wrap in bounded exponential-backoff retry so a transient
        # timeout/429/5xx on the invoke below is retried transparently. Retry is the
        # outermost layer (no-op when disabled/max_attempts<=1).
        llm_with_tools = apply_retry(llm.bind_tools(tools), _retry_cfg)
```
→
```python
        # ``llm`` is an LLMAdapter — already retry-wrapped at construction (see
        # app.llm.openrouter_adapter.OpenrouterAdapter.build). bind_tools re-applies
        # that same retry policy to the tool-bound runnable.
        llm_with_tools = llm.bind_tools(tools)
```

- [ ] **Step 3: Run tests to verify nothing broke**

Run: `uv run pytest tests/test_nodes.py tests/test_tasks.py tests/test_hooks.py -v`
Expected: PASS (these files' `fake_llm.with_retry.return_value = ...` mock setup lines become dead/unused code paths — harmless, `apply_retry` is simply never called from `nodes.py` anymore. Leave those mock lines as-is; they cause no failures.)

- [ ] **Step 4: Commit**

```bash
git add app/graph/nodes.py
git commit -m "refactor: nodes.py no longer manually retry-wraps the bound LLM (adapter owns it)"
```

---

### Task 7: `app/graph/graph.py` — thread retry policy + provider into summarizer/reflector builds

**Files:**
- Modify: `app/graph/graph.py:61-63,117-118`

**Interfaces:**
- Consumes: `profile.load_retry_config()` — a real, already-existing `AgentProfile` method. `profile.provider` is NOT yet a real field at this point in the task order (Task 8, later in this plan, adds it) — access it defensively via `getattr(profile, "provider", None)`, the same pattern `get_agent_llm` already uses in `app/core/config.py`. **Do not use bare `profile.provider` here** — it raises `AttributeError` on every real graph build until Task 8 lands (this was caught by task review during execution and fixed; recorded here so the plan matches what was actually built). Once Task 8 adds the real field, this `getattr` becomes redundant-but-harmless; a later cleanup pass may simplify it to direct attribute access.

- [ ] **Step 1: Confirm no test directly unit-tests these two helpers**

Run: `uv run pytest tests/ -k "compaction or memory_reflection" -v`
Expected: PASS (baseline). No test constructs `_build_compaction_node`/`_build_reflect_node` directly with a fake profile lacking `load_retry_config`, so this task needs no test changes — only a behavior-preserving code change.

- [ ] **Step 2: Thread retry_cfg + provider into the summarizer build**

In `app/graph/graph.py`, replace:

```python
    summarizer = None
    if cfg.strategy == "hybrid":
        summarizer = make_summarizer(get_summary_llm(cfg, model), cfg)
```
→
```python
    summarizer = None
    if cfg.strategy == "hybrid":
        summarizer = make_summarizer(
            get_summary_llm(
                cfg, model, retry_cfg=profile.load_retry_config(),
                provider=getattr(profile, "provider", None),
            ),
            cfg,
        )
```

- [ ] **Step 3: Thread retry_cfg + provider into the reflector build**

Replace:

```python
    model = profile.model or OPENROUTER_MODEL
    reflector = make_reflector(get_reflection_llm(cfg, model), cfg)
```
→
```python
    model = profile.model or OPENROUTER_MODEL
    reflector = make_reflector(
        get_reflection_llm(
            cfg, model, retry_cfg=profile.load_retry_config(),
            provider=getattr(profile, "provider", None),
        ),
        cfg,
    )
```

- [ ] **Step 4: Run tests to verify nothing broke**

Run: `uv run pytest tests/ -k "graph or compaction or memory" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/graph/graph.py
git commit -m "refactor: graph.py threads the agent's retry policy + provider into summary/reflection LLM builds"
```

---

### Task 8: `AgentProfile.provider` — the per-agent LLM provider switch

**Files:**
- Modify: `app/core/agent_profiles.py:78,245,321` (field + both loaders)
- Test: `tests/test_agent_profile_provider.py`

**Interfaces:**
- Produces: `AgentProfile.provider: str | None = None`, parsed from `meta.yaml` `provider:` (folder agents) and `*.agent.md` frontmatter `provider:` (subagents).

- [ ] **Step 1: Write the failing tests**

Create `tests/test_agent_profile_provider.py`:

```python
"""Tests for AgentProfile.provider — the per-agent LLM-provider switch."""

from __future__ import annotations

import yaml


def test_profile_loads_provider_from_meta(tmp_path):
    from app.core.agent_profiles import _load_profile_dir

    agent_dir = tmp_path / "myagent"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text(yaml.dump({"name": "X", "provider": "openrouter"}))
    profile = _load_profile_dir(agent_dir)
    assert profile.provider == "openrouter"


def test_profile_provider_absent_is_none(tmp_path):
    from app.core.agent_profiles import _load_profile_dir

    agent_dir = tmp_path / "myagent"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text(yaml.dump({"name": "X"}))
    profile = _load_profile_dir(agent_dir)
    assert profile.provider is None


def test_subagent_md_loads_provider(tmp_path):
    from app.core.agent_profiles import _load_subagent_md

    md_path = tmp_path / "scout.agent.md"
    md_path.write_text("---\nname: Scout\nprovider: openrouter\n---\nBody text.\n")
    profile = _load_subagent_md(md_path)
    assert profile.provider == "openrouter"


def test_subagent_md_provider_absent_is_none(tmp_path):
    from app.core.agent_profiles import _load_subagent_md

    md_path = tmp_path / "scout.agent.md"
    md_path.write_text("---\nname: Scout\n---\nBody text.\n")
    profile = _load_subagent_md(md_path)
    assert profile.provider is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_agent_profile_provider.py -v`
Expected: FAIL with `AttributeError: 'AgentProfile' object has no attribute 'provider'`

- [ ] **Step 3: Add the field and wire both loaders**

In `app/core/agent_profiles.py`, replace:

```python
    model: str | None = None  # OpenRouter model id; None → OPENROUTER_MODEL env default
```
→
```python
    model: str | None = None  # OpenRouter model id; None → OPENROUTER_MODEL env default
    provider: str | None = None  # LLM provider id (app.llm.factory registry); None → "openrouter"
```

In `_load_profile_dir`, replace:

```python
        model=(meta.get("model") or None),
        reasoning_effort=(meta.get("reasoning_effort") or None),
    )
```
→
```python
        model=(meta.get("model") or None),
        provider=(meta.get("provider") or None),
        reasoning_effort=(meta.get("reasoning_effort") or None),
    )
```

In `_load_subagent_md`, replace:

```python
        model=(frontmatter.get("model") or None),
        reasoning_effort=(frontmatter.get("reasoning_effort") or None),
```
→
```python
        model=(frontmatter.get("model") or None),
        provider=(frontmatter.get("provider") or None),
        reasoning_effort=(frontmatter.get("reasoning_effort") or None),
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_agent_profile_provider.py tests/test_agent_profiles.py tests/test_subagent_md.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/core/agent_profiles.py tests/test_agent_profile_provider.py
git commit -m "feat: AgentProfile.provider — per-agent LLM provider switch (meta.yaml / *.agent.md)"
```

---

### Task 9: `manage_agents.py set-provider`

**Files:**
- Modify: `app/cli/manage_agents.py` (new `cmd_set_provider` + subparser)
- Test: `tests/test_manage_agents_provider.py`

**Interfaces:**
- Consumes: `AGENTS_DIR`, `_read_meta`, `_write_meta` (existing module-level helpers in `app/cli/manage_agents.py`).
- Produces: `python -m app.cli.manage_agents set-provider <agent_id> <provider>`, writing/clearing `provider:` in that agent's `meta.yaml`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_manage_agents_provider.py`:

```python
"""Tests for `manage_agents set-provider` (mirrors `set-model`, which has no
prior dedicated test coverage — this covers only the new command)."""

from __future__ import annotations

import argparse

import yaml

import app.cli.manage_agents as manage_agents


def _agent_dir(tmp_path, monkeypatch, agent_id="demo"):
    agents_dir = tmp_path / "agents"
    agent_dir = agents_dir / agent_id
    agent_dir.mkdir(parents=True)
    (agent_dir / "meta.yaml").write_text(yaml.dump({"name": agent_id}))
    monkeypatch.setattr(manage_agents, "AGENTS_DIR", agents_dir)
    return agent_dir


def test_set_provider_writes_meta(tmp_path, monkeypatch):
    agent_dir = _agent_dir(tmp_path, monkeypatch)
    args = argparse.Namespace(agent_id="demo", provider="anthropic")
    assert manage_agents.cmd_set_provider(args) == 0
    meta = yaml.safe_load((agent_dir / "meta.yaml").read_text())
    assert meta["provider"] == "anthropic"


def test_set_provider_none_clears_override(tmp_path, monkeypatch):
    agent_dir = _agent_dir(tmp_path, monkeypatch)
    (agent_dir / "meta.yaml").write_text(
        yaml.dump({"name": "demo", "provider": "anthropic"})
    )
    args = argparse.Namespace(agent_id="demo", provider="none")
    assert manage_agents.cmd_set_provider(args) == 0
    meta = yaml.safe_load((agent_dir / "meta.yaml").read_text())
    assert "provider" not in meta


def test_set_provider_missing_agent_errors(tmp_path, monkeypatch):
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    monkeypatch.setattr(manage_agents, "AGENTS_DIR", agents_dir)
    args = argparse.Namespace(agent_id="ghost", provider="anthropic")
    assert manage_agents.cmd_set_provider(args) == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_manage_agents_provider.py -v`
Expected: FAIL with `AttributeError: module 'app.cli.manage_agents' has no attribute 'cmd_set_provider'`

- [ ] **Step 3: Add the command**

In `app/cli/manage_agents.py`, insert after `cmd_set_model` (before `cmd_set_default`):

```python
def cmd_set_provider(args: argparse.Namespace) -> int:
    agent_dir = AGENTS_DIR / args.agent_id
    if not agent_dir.exists():
        print(f"Agent '{args.agent_id}' not found.", file=sys.stderr)
        return 1
    meta = _read_meta(agent_dir)
    meta.setdefault("name", args.agent_id)
    # An empty/"none" value clears the override so the agent uses the default provider.
    if not args.provider or args.provider.lower() in ("none", "null", "default"):
        meta.pop("provider", None)
        _write_meta(agent_dir, meta)
        print(f"Agent '{args.agent_id}' now uses the default provider (openrouter).")
    else:
        meta["provider"] = args.provider
        _write_meta(agent_dir, meta)
        print(f"Agent '{args.agent_id}' provider set to '{args.provider}'.")
    return 0
```

Insert the subparser after the `p_model` block (before `sub.add_parser("sync-launch", ...)`):

```python
    p_provider = sub.add_parser("set-provider", help="Set (or clear) an agent's LLM provider")
    p_provider.add_argument("agent_id")
    p_provider.add_argument(
        "provider",
        help="LLM provider id (e.g. 'openrouter'), or 'none' to clear the override",
    )
    p_provider.set_defaults(func=cmd_set_provider)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_manage_agents_provider.py -v`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add app/cli/manage_agents.py tests/test_manage_agents_provider.py
git commit -m "feat: manage_agents set-provider command"
```

---

### Task 10: Full verification

**Files:** none (verification only)

- [ ] **Step 1: Run the full test suite**

Run: `uv run pytest tests/ -q`
Expected: all tests PASS, zero failures/errors. If anything fails, it is almost certainly a missed `app.core.model_specs` reference — re-run `grep -rn "app.core.model_specs\|app\\.core\\.model_specs" tests/ app/` (should return nothing) and `grep -rn "core import model_specs\|core\\.model_specs" tests/ app/` to find and fix any remaining stale import.

- [ ] **Step 2: Run mypy on the whole project**

Run: `uv run mypy .`
Expected: no errors. Fix any type issues surfaced (most likely around `Runnable`/`LanguageModelInput` generics in `app/llm/`) before considering the task done.

- [ ] **Step 3: Manual smoke test — a real turn through the adapter**

Run: `uv run python -m app.cli.chat_once --user smoke-test --message "Say the word banana and nothing else."`
Expected: JSON output with a `reply` field containing "banana" (confirms `get_agent_llm` → `OpenrouterAdapter` → real OpenRouter call → LangGraph tool-calling loop all work end-to-end). Requires `OPENROUTER_API_KEY` to be set in `.env`.

- [ ] **Step 4: Manual smoke test — provider switch fails fast on a bogus value**

Run: `uv run python -m app.cli.manage_agents set-provider default bogus-provider`
Then: `uv run python -m app.cli.chat_once --user smoke-test --message "hi"`
Expected: the second command fails with `ValueError: Unknown LLM provider 'bogus-provider'. Available: ['openrouter']` (proves the fail-fast path is live end-to-end). Clean up afterward:
Run: `uv run python -m app.cli.manage_agents set-provider default none`

- [ ] **Step 5: Final commit (if any stragglers were fixed in Steps 1-2)**

```bash
git add -A
git status
```
Only commit if Steps 1-2 required fixes beyond what earlier tasks already committed:
```bash
git commit -m "fix: address stragglers from full-suite mypy/pytest verification"
```
