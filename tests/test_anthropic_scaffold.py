"""The anthropic scaffold is an inert developer reference: importable, with a
static capability table, but NOT registered and NOT wired to any SDK."""

from __future__ import annotations

import pytest


def test_scaffold_modules_import():
    from ziro.llm.providers.anthropic import PROVIDER
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter
    from ziro.llm.providers.anthropic.catalog import AnthropicCapabilities

    assert PROVIDER.stub is True
    assert PROVIDER.adapter_loader() is AnthropicAdapter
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
