"""The provider-neutral capability facade dispatches by provider."""

from __future__ import annotations

import pytest

from ziro.llm import capabilities
from ziro.llm.providers.openrouter import catalog as client
from ziro.llm.providers.openrouter.catalog import ModelSpec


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
    assert capabilities.supports_parameter("m", "max_tokens", "openrouter") is True
    assert capabilities.supports_parameter("m", "reasoning") is False  # provider defaults to None


def test_input_modalities():
    assert "image" in capabilities.input_modalities("m")


def test_none_model_returns_none():
    assert capabilities.get_context_length(None) is None
    assert capabilities.input_modalities(None) is None


def test_list_models_dispatches_to_provider_source():
    # The active provider's own model list (here, the seeded OpenRouter catalog).
    assert capabilities.list_models() == ["m"]
    assert capabilities.list_models("openrouter") == ["m"]


def test_unknown_provider_raises():
    with pytest.raises(ValueError, match="Unknown LLM provider 'ghost'"):
        capabilities.get_context_length("m", "ghost")


def test_answers_from_per_source():
    from ziro.llm.custom import CustomCapabilities
    from ziro.llm.providers.anthropic.catalog import AnthropicCapabilities
    from ziro.llm.providers.openai.catalog import OpenAICapabilities
    from ziro.llm.providers.openrouter.catalog import OpenRouterCapabilities

    assert OpenRouterCapabilities.answers_from == "catalog"
    assert AnthropicCapabilities.answers_from == "fallback"
    assert OpenAICapabilities.answers_from == "fallback"
    assert CustomCapabilities.answers_from == "fallback"


def test_native_sources_support_tools():
    from ziro.llm.providers.anthropic.catalog import AnthropicCapabilities
    from ziro.llm.providers.openai.catalog import OpenAICapabilities

    assert AnthropicCapabilities().supports_parameter("claude-sonnet-5", "tools") is True
    assert OpenAICapabilities().supports_parameter("gpt-4o", "tools") is True


def test_custom_declared_modalities():
    from ziro.llm.custom import CustomCapabilities

    bare = CustomCapabilities(label="acme", style="openai", base_url="", headers={}, models=["x"])
    assert bare.declared_modalities() is None
    declared = CustomCapabilities(
        label="acme",
        style="openai",
        base_url="",
        headers={},
        models=["x"],
        input_modalities=["text", "image"],
    )
    assert declared.declared_modalities() == frozenset({"text", "image"})
