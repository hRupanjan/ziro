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


_FIELDS = {"vision", "reasoning", "tools", "long_context", "context_length", "max_output"}


def _seed_r(monkeypatch):
    monkeypatch.setitem(
        client._CATALOG, "r", ModelSpec("r", None, None, frozenset({"max_tokens", "tools", "reasoning"}))
    )


def _user_models_yaml(text):
    import os
    from pathlib import Path

    home = Path(os.environ["ZIRO_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / "models.yaml").write_text(text)


def test_record_shape_per_builtin_provider():
    for model, provider in (("m", "openrouter"), ("claude-sonnet-5", "anthropic"), ("gpt-4o", "openai")):
        rec = capabilities.model_capabilities(model, provider)
        assert set(rec.sources) == _FIELDS
        expected = "catalog" if provider == "openrouter" else "fallback"
        assert set(rec.sources.values()) == {expected}
    rec = capabilities.model_capabilities("m", "openrouter")
    assert rec.vision is True
    assert rec.tools is False
    assert rec.reasoning is False
    assert rec.context_length == 200000
    assert rec.max_output == 8192
    assert rec.long_context is True
    rec = capabilities.model_capabilities("claude-sonnet-5", "anthropic")
    assert rec.vision is True and rec.reasoning is True and rec.tools is True
    assert rec.context_length == 200000
    assert rec.max_output == 64000


def test_long_context_threshold_and_unknown(monkeypatch):
    _seed_r(monkeypatch)
    _user_models_yaml("long_context_tokens: 300000")
    assert capabilities.model_capabilities("m", "openrouter").long_context is False
    assert capabilities.model_capabilities("r", "openrouter").long_context is None


def test_override_flips_and_labels():
    _user_models_yaml("capabilities: {openrouter: {m: {vision: false, context_length: 500000}}}")
    rec = capabilities.model_capabilities("m", "openrouter")
    assert rec.vision is False
    assert rec.sources["vision"] == "override"
    assert rec.context_length == 500000
    assert rec.sources["context_length"] == "override"
    assert rec.long_context is True
    assert rec.sources["long_context"] == "override"


def test_untrusted_override_only_narrows(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / ".ziro").mkdir(parents=True)
    (root / ".ziro" / "models.yaml").write_text("capabilities: {openrouter: {m: {tools: true}}}")
    monkeypatch.setenv("ZIRO_PROJECT", str(root))
    rec = capabilities.model_capabilities("m", "openrouter")
    assert rec.tools is False
    assert rec.sources["tools"] == "catalog"


def test_media_rejection_is_per_thread(monkeypatch):
    monkeypatch.setattr(capabilities, "_REJECTED", set())
    capabilities.mark_rejected("m", "openrouter", {"image"}, thread="t1")
    rec = capabilities.model_capabilities("m", "openrouter", "t1")
    assert rec.vision is False
    assert rec.sources["vision"] == "runtime"
    for thread in ("t2", None):
        rec = capabilities.model_capabilities("m", "openrouter", thread)
        assert rec.vision is True
        assert rec.sources["vision"] == "catalog"


def test_custom_provider_without_data_is_unknown(monkeypatch):
    from ziro.llm import registry
    from ziro.llm.custom import CustomCapabilities, CustomConnection
    from ziro.llm.models import ProviderSpec

    monkeypatch.setitem(
        registry._PROVIDERS,
        "acme",
        ProviderSpec(
            name="acme",
            adapter_loader=lambda: object,
            capabilities=CustomCapabilities(label="acme", style="openai", base_url="", headers={}, models=["x"]),
            connection=CustomConnection("acme", "", {}),
        ),
    )
    rec = capabilities.model_capabilities("x", "acme")
    values = (rec.vision, rec.reasoning, rec.tools, rec.long_context, rec.context_length, rec.max_output)
    assert values == (None,) * 6
    assert set(rec.sources) == _FIELDS
    assert set(rec.sources.values()) == {"fallback"}
