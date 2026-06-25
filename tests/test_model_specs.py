"""Tests for OpenRouter model-capability lookup + LLM param gating."""

import pytest

from app.core import config as config_mod
from app.core import model_specs as ms
from app.core.model_specs import ModelSpec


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
    # top_provider context_length wins (the stricter, provider-actual value).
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
    # Unknown model → None (permissive), never False.
    assert ms.supports_parameter("ghost", "max_tokens") is None


def test_get_model_spec_none_input():
    assert ms.get_model_spec(None) is None


# --------------------------------------------------------------------------- #
# get_llm parameter gating
# --------------------------------------------------------------------------- #
def test_get_llm_sets_max_tokens_when_supported(monkeypatch):
    _seed(monkeypatch, {"m": ModelSpec("m", 128000, 8192, frozenset({"max_tokens"}))})
    llm = config_mod.get_llm("m", max_tokens=5000)
    assert llm.max_tokens == 5000


def test_get_llm_drops_max_tokens_when_unsupported(monkeypatch):
    _seed(monkeypatch, {"m": ModelSpec("m", 128000, None, frozenset({"tools"}))})
    llm = config_mod.get_llm("m", max_tokens=5000)
    assert llm.max_tokens is None


def test_get_llm_permissive_when_catalog_empty(monkeypatch):
    # Unknown model (empty catalog) → assume support, set max_tokens.
    llm = config_mod.get_llm("ghost", max_tokens=5000)
    assert llm.max_tokens == 5000


def test_get_llm_reasoning_rides_extra_body_not_responses_api(monkeypatch):
    # Regression: reasoning must go through OpenRouter's Chat Completions
    # ``extra_body`` — NOT the ChatOpenAI ``reasoning=`` ctor param, which flips
    # langchain-openai to the Responses API and corrupts streamed reasoning history
    # (the multi-turn 400 in the TUI/voice path).
    monkeypatch.setattr(config_mod, "OPENROUTER_REASONING_EFFORT", "medium")
    _seed(monkeypatch, {"m": ModelSpec("m", 128000, 8192, frozenset({"reasoning"}))})
    llm = config_mod.get_llm("m")
    assert llm.extra_body == {"reasoning": {"effort": "medium"}}
    # not on the Responses API, and the reasoning= ctor param is unset
    assert getattr(llm, "use_responses_api", False) in (False, None)
    assert getattr(llm, "reasoning", None) is None


def test_get_llm_no_reasoning_when_unsupported(monkeypatch):
    monkeypatch.setattr(config_mod, "OPENROUTER_REASONING_EFFORT", "medium")
    _seed(monkeypatch, {"m": ModelSpec("m", 128000, 8192, frozenset({"tools"}))})
    llm = config_mod.get_llm("m")
    assert getattr(llm, "extra_body", None) in (None, {})
