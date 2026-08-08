"""OpenAIAdapter over a faked ChatOpenAI — build() kwargs gating, connection
forwarding, bind_tools re-wrap, invoke/stream delegation, and the catalog-backed
introspection accessors. Mirrors tests/test_anthropic_adapter.py conventions;
never constructs a real ChatOpenAI or hits the network."""

from __future__ import annotations

import langchain_openai
import pytest
from langchain_core.messages import AIMessage, AIMessageChunk
from pydantic import SecretStr

from ziro.core.retry import RetryConfig
from ziro.llm.models import Connection, GenParams


class _FakeChatOpenAI:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        # Real ChatOpenAI exposes model_name; the adapter's .model reads it.
        self.model_name = kwargs.get("model")
        self.bound_tools = None

    def invoke(self, messages, config=None, **kw):
        return AIMessage(content="hi")

    async def ainvoke(self, messages, config=None, **kw):
        return AIMessage(content="hi-async")

    def stream(self, messages, config=None, **kw):
        yield AIMessageChunk(content="a")
        yield AIMessageChunk(content="b")

    async def astream(self, messages, config=None, **kw):
        yield AIMessageChunk(content="x")

    def bind_tools(self, tools):
        bound = _FakeChatOpenAI(model=self.model_name)
        bound.bound_tools = tools
        return bound

    def with_retry(self, **kwargs):
        # apply_retry(RetryConfig(enabled=True)) calls this; the fake needs a
        # no-op so construction doesn't crash. Returns self so identity holds for
        # the disabled-retry path assertions.
        return self


@pytest.fixture(autouse=True)
def _fake(monkeypatch):
    monkeypatch.setattr(langchain_openai, "ChatOpenAI", _FakeChatOpenAI)


def _build(*, model="gpt-4o", connection=None, retry_cfg=None, **params):
    from ziro.llm.providers.openai.adapter import OpenAIAdapter

    return OpenAIAdapter.build(
        model=model,
        connection=connection or Connection(api_key="sk-test"),
        params=GenParams(**params),
        retry_cfg=retry_cfg or RetryConfig(enabled=False),
    )


# --------------------------------------------------------------------------- #
# build() kwargs gating
# --------------------------------------------------------------------------- #
def test_build_returns_adapter_and_sets_model():
    from ziro.llm.providers.openai.adapter import OpenAIAdapter

    adapter = _build()
    assert isinstance(adapter, OpenAIAdapter)
    assert adapter.model == "gpt-4o"


def test_build_forwards_max_tokens_temperature_and_reasoning():
    adapter = _build(max_tokens=500, temperature=0.3, reasoning_effort="high")
    kw = adapter.chat_model.kwargs
    assert kw["max_completion_tokens"] == 500
    assert kw["temperature"] == 0.3
    assert kw["reasoning_effort"] == "high"


def test_build_omits_unset_params():
    adapter = _build()  # GenParams() → all None
    kw = adapter.chat_model.kwargs
    assert "max_completion_tokens" not in kw
    assert "temperature" not in kw
    assert "reasoning_effort" not in kw


def test_build_off_effort_drops_reasoning():
    adapter = _build(reasoning_effort="off")
    assert "reasoning_effort" not in adapter.chat_model.kwargs


def test_build_forwards_connection_key_base_url_headers():
    adapter = _build(
        connection=Connection(
            api_key="sk-abc", base_url="https://proxy/v1", headers={"X-Org": "foo"}
        )
    )
    kw = adapter.chat_model.kwargs
    assert isinstance(kw["api_key"], SecretStr)
    assert kw["api_key"].get_secret_value() == "sk-abc"
    assert kw["base_url"] == "https://proxy/v1"
    assert kw["default_headers"] == {"X-Org": "foo"}


def test_build_native_base_url_is_none():
    adapter = _build(connection=Connection(api_key="k"))
    assert adapter.chat_model.kwargs["base_url"] is None
    assert adapter.chat_model.kwargs["default_headers"] == {}


# --------------------------------------------------------------------------- #
# retry wrapping / delegation
# --------------------------------------------------------------------------- #
def test_disabled_retry_runnable_is_the_chat_model():
    adapter = _build(retry_cfg=RetryConfig(enabled=False))
    assert adapter.runnable is adapter.chat_model


def test_invoke_and_ainvoke_delegate():
    adapter = _build()
    assert adapter.invoke("hello").content == "hi"


async def test_ainvoke_delegates():
    adapter = _build()
    result = await adapter.ainvoke("hello")
    assert result.content == "hi-async"


def test_stream_yields_chunks():
    adapter = _build()
    chunks = [c.content for c in adapter.stream("hi")]
    assert chunks == ["a", "b"]


async def test_astream_yields_chunks():
    adapter = _build()
    chunks = [c.content async for c in adapter.astream("hi")]
    assert chunks == ["x"]


# --------------------------------------------------------------------------- #
# bind_tools re-wrap
# --------------------------------------------------------------------------- #
def test_bind_tools_returns_new_adapter_preserving_chat_model():
    from langchain_core.tools import tool

    @tool
    def sample(x: int) -> int:
        """double it"""
        return x * 2

    adapter = _build()
    bound = adapter.bind_tools([sample])
    assert bound is not adapter
    # The un-retried chat_model is preserved for introspection.
    assert bound.chat_model is adapter.chat_model
    assert bound.model == "gpt-4o"


# --------------------------------------------------------------------------- #
# catalog-backed introspection accessors
# --------------------------------------------------------------------------- #
def test_context_window_and_max_output_from_catalog():
    adapter = _build(model="gpt-4o")
    assert adapter.context_window() == 128_000
    assert adapter.max_output_tokens() == 16_384


def test_supports_delegates_to_catalog():
    adapter = _build(model="gpt-4o")
    assert adapter.supports("temperature") is True
    assert adapter.supports("top_p") is False
