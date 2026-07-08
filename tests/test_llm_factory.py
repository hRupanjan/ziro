"""Tests for the LLM provider registry."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _fake_conn(monkeypatch):
    # Inject a fake Connection so no real env / key is needed.
    from ziro.llm.providers.openrouter.connection import OpenRouterConnection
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
    from ziro.llm.registry import build_adapter
    from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter

    adapter = build_adapter(None, **_kwargs())
    assert isinstance(adapter, OpenrouterAdapter)


def test_build_adapter_explicit_openrouter():
    from ziro.llm.registry import build_adapter
    from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter

    adapter = build_adapter("openrouter", **_kwargs())
    assert isinstance(adapter, OpenrouterAdapter)


def test_build_adapter_unknown_provider_raises():
    from ziro.llm.registry import build_adapter

    with pytest.raises(ValueError, match="Unknown LLM provider 'bogus'"):
        build_adapter("bogus", **_kwargs())


def test_build_adapter_threads_retry_cfg():
    from ziro.core.retry import RetryConfig
    from ziro.llm.registry import build_adapter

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


def test_available_providers_lists_registered_non_stub():
    from ziro.llm.registry import available_providers

    provs = available_providers()
    assert "openrouter" in provs
    assert provs == sorted(provs)  # sorted
