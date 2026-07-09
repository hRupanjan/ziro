"""Tests for OpenRouter model-capability lookup (relocated from
app/core/model_specs.py — see docs/superpowers/specs/2026-07-02-llm-adapter-design.md)."""

import pytest

from ziro.llm.providers.openrouter import catalog as ms
from ziro.llm.providers.openrouter.catalog import ModelSpec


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


def test_parse_entry_sets_provider_from_vendor_prefix():
    entry = {"id": "anthropic/claude-3.5-sonnet", "context_length": 200000}
    spec = ms._parse_entry(entry)
    assert spec.provider == "anthropic"


def test_parse_entry_provider_empty_when_no_slash():
    entry = {"id": "no-vendor-prefix", "context_length": 100}
    spec = ms._parse_entry(entry)
    assert spec.provider == ""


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


# --------------------------------------------------------------------------- #
# disk cache round-trip (provider back-compat)
# --------------------------------------------------------------------------- #
def test_spec_to_dict_from_dict_round_trips_provider():
    spec = ModelSpec(
        "anthropic/claude-3.5-sonnet",
        200000,
        8192,
        frozenset({"max_tokens"}),
        provider="anthropic",
    )
    d = ms._spec_to_dict(spec)
    assert d["provider"] == "anthropic"
    restored = ms._spec_from_dict(d)
    assert restored.provider == "anthropic"


def test_spec_from_dict_derives_provider_when_key_absent():
    # Simulates a disk cache file written before the `provider` field existed.
    d = {
        "id": "openai/gpt-4o",
        "context_length": 128000,
        "max_completion_tokens": 4096,
        "supported_parameters": ["max_tokens"],
        "input_modalities": ["text"],
    }
    restored = ms._spec_from_dict(d)
    assert restored.provider == "openai"


# --------------------------------------------------------------------------- #
# list_model_ids / list_providers
# --------------------------------------------------------------------------- #
def _spec(model_id, provider):
    return ModelSpec(model_id, None, None, frozenset(), provider=provider)


def test_list_model_ids_no_filter_returns_all_sorted(monkeypatch):
    _seed(
        monkeypatch,
        {
            "openai/gpt-4o": _spec("openai/gpt-4o", "openai"),
            "anthropic/claude-3.5-sonnet": _spec("anthropic/claude-3.5-sonnet", "anthropic"),
        },
    )
    assert ms.list_model_ids() == ["anthropic/claude-3.5-sonnet", "openai/gpt-4o"]


def test_list_model_ids_filters_by_provider(monkeypatch):
    _seed(
        monkeypatch,
        {
            "openai/gpt-4o": _spec("openai/gpt-4o", "openai"),
            "anthropic/claude-3.5-sonnet": _spec("anthropic/claude-3.5-sonnet", "anthropic"),
            "anthropic/claude-3-opus": _spec("anthropic/claude-3-opus", "anthropic"),
        },
    )
    assert ms.list_model_ids(provider="anthropic") == [
        "anthropic/claude-3-opus",
        "anthropic/claude-3.5-sonnet",
    ]


def test_list_model_ids_unknown_provider_returns_empty(monkeypatch):
    _seed(monkeypatch, {"openai/gpt-4o": _spec("openai/gpt-4o", "openai")})
    assert ms.list_model_ids(provider="ghost-vendor") == []


def test_list_providers_returns_sorted_distinct(monkeypatch):
    _seed(
        monkeypatch,
        {
            "openai/gpt-4o": _spec("openai/gpt-4o", "openai"),
            "anthropic/claude-3.5-sonnet": _spec("anthropic/claude-3.5-sonnet", "anthropic"),
            "anthropic/claude-3-opus": _spec("anthropic/claude-3-opus", "anthropic"),
        },
    )
    assert ms.list_providers() == ["anthropic", "openai"]


def test_list_providers_excludes_empty_provider(monkeypatch):
    _seed(monkeypatch, {"no-vendor-prefix": _spec("no-vendor-prefix", "")})
    assert ms.list_providers() == []
