"""Tests for the LLMAdapter interface and its OpenrouterAdapter implementation.

Split across this plan's tasks: this file starts with the ABC contract (Task 1)
and grows OpenrouterAdapter-specific tests (Task 3).
"""

from __future__ import annotations

import pytest


def test_llm_adapter_cannot_be_instantiated_directly():
    from ziro.llm.adapter import LLMAdapter

    with pytest.raises(TypeError):
        LLMAdapter()  # type: ignore[abstract]


def test_llm_adapter_declares_expected_abstract_surface():
    from ziro.llm.adapter import LLMAdapter

    expected = {
        "invoke", "ainvoke", "stream", "astream", "bind_tools",
        "model", "context_window", "max_output_tokens", "supports", "build",
    }
    assert expected <= LLMAdapter.__abstractmethods__


# =========================================================================== #
# OpenrouterAdapter
# =========================================================================== #
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

from ziro.core.retry import RetryConfig


def test_openrouter_adapter_is_an_llm_adapter():
    from ziro.llm.adapter import LLMAdapter
    from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter

    assert issubclass(OpenrouterAdapter, LLMAdapter)


def _build(retry_cfg=None, **kw):
    from ziro.llm.models import Connection, GenParams
    from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter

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


def test_build_returns_openrouter_adapter():
    from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter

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
    from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter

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
    import ziro.llm.providers.openrouter.catalog as catalog
    from ziro.llm.providers.openrouter.catalog import ModelSpec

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
    import ziro.llm.providers.openrouter.catalog as catalog

    monkeypatch.setattr(catalog, "_CATALOG", {})
    adapter = _build(retry_cfg=RetryConfig(enabled=False))
    assert adapter.context_window() is None
    assert adapter.max_output_tokens() is None
    assert adapter.supports("max_tokens") is None


def test_invoke_undoes_doubled_stream_metadata(monkeypatch):
    """OpenRouter repeats finish_reason on the usage chunk; merging streamed chunks
    concatenates it, so a returned error read "errorerror" and slipped past
    the `== "error"` check in agent_node."""
    adapter = _build(retry_cfg=RetryConfig(enabled=False))

    def fake_invoke(self, messages, config=None, **kwargs):
        return AIMessage(content="", response_metadata={
            "finish_reason": "errorerror",
            "native_finish_reason": "stopstopstop",
            "model_name": "google/gemini-2.5-flash-litegoogle/gemini-2.5-flash-lite",
            "service_tier": "default",
        })

    monkeypatch.setattr(ChatOpenAI, "invoke", fake_invoke)
    md = adapter.invoke("hello").response_metadata
    assert md["finish_reason"] == "error"
    assert md["native_finish_reason"] == "stop"
    assert md["model_name"] == "google/gemini-2.5-flash-lite"
    assert md["service_tier"] == "default"


def test_default_uncallable_binds_nothing():
    from ziro.llm.adapter import LLMAdapter

    bound: list[list] = []

    class Third(LLMAdapter):
        """A third-party adapter: the abstract methods only."""

        invoke = ainvoke = stream = astream = context_window = max_output_tokens = supports = build = None  # type: ignore[assignment]
        model = "m"  # type: ignore[assignment]

        def bind_tools(self, tools):
            bound.append(tools)
            return self

    adapter = Third()
    assert adapter.bind_tools_uncallable([object()]) is adapter  # type: ignore[list-item]
    assert bound == [[]]
