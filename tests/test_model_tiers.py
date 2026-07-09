"""Model-tier token resolution: ${TIER_MODEL} -> a concrete model id."""

from __future__ import annotations


def test_tier_tokens_generated_from_model_tiers():
    from ziro.llm.model_tiers import TIER_TOKENS

    assert TIER_TOKENS == {
        "${PLANNING_MODEL}": "planning",
        "${EXECUTION_MODEL}": "execution",
        "${FAST_EXECUTION_MODEL}": "fast_execution",
    }


def test_resolve_tier_model_reads_env(monkeypatch):
    from ziro.llm.model_tiers import resolve_tier_model

    monkeypatch.setenv("OPENROUTER_PLANNING_MODEL", "big/reasoner")
    assert resolve_tier_model("planning", "openrouter") == "big/reasoner"


def test_resolve_tier_model_collapses_to_provider_default(monkeypatch):
    from ziro.llm.model_tiers import resolve_tier_model

    monkeypatch.delenv("OPENROUTER_EXECUTION_MODEL", raising=False)
    monkeypatch.setenv("OPENROUTER_MODEL", "std/model")
    assert resolve_tier_model("execution", "openrouter") == "std/model"


def test_resolve_model_token_matches_whole_value_only(monkeypatch):
    from ziro.llm.model_tiers import resolve_model_token

    monkeypatch.setenv("OPENROUTER_FAST_EXECUTION_MODEL", "cheap/model")
    assert resolve_model_token("${FAST_EXECUTION_MODEL}", "openrouter") == "cheap/model"
    # a literal id is passed through unchanged, even one that CONTAINS token text
    assert resolve_model_token("vendor/foo-${FAST_EXECUTION_MODEL}-bar", "openrouter") == \
        "vendor/foo-${FAST_EXECUTION_MODEL}-bar"
    assert resolve_model_token("literal/id", "openrouter") == "literal/id"
    assert resolve_model_token(None, "openrouter") is None
