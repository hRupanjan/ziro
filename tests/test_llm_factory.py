"""Tests for the LLM provider registry."""

from __future__ import annotations

import pytest


def _kwargs(**over):
    kw = dict(model="m", api_key="k", base_url="https://example.invalid/v1")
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
