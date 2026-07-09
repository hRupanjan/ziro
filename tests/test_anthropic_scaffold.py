"""The anthropic provider: importable, with a static-fallback capability table,
registered and wired to langchain-anthropic's ChatAnthropic."""

from __future__ import annotations


def test_scaffold_modules_import():
    from ziro.llm.providers.anthropic import PROVIDER
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter
    from ziro.llm.providers.anthropic.catalog import AnthropicCapabilities

    assert PROVIDER.stub is False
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

