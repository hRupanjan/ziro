import pytest

from ziro.plugins.model_map import cc_effort_to_ziro, cc_model_to_token


@pytest.mark.parametrize("value,token", [
    ("opus", "${PLANNING_MODEL}"), ("fable", "${PLANNING_MODEL}"),
    ("sonnet", "${EXECUTION_MODEL}"), ("Haiku", "${FAST_EXECUTION_MODEL}"),
    ("sonnet[1m]", "${EXECUTION_MODEL}"),
    ("claude-opus-4-1-20250805", "${PLANNING_MODEL}"),
    ("claude-3-5-sonnet-latest", "${EXECUTION_MODEL}"),
    ("claude-haiku-4-5", "${FAST_EXECUTION_MODEL}"),
    ("inherit", None), (None, None), ("", None), ("gpt-4o", None), ("claude-unknown", None),
])
def test_model_alias_to_tier_token(value, token):
    assert cc_model_to_token(value) == token


def test_token_resolves_on_active_provider_with_fallback(monkeypatch):
    from ziro.llm.model_tiers import resolve_model_token

    monkeypatch.setenv("OPENROUTER_EXECUTION_MODEL", "acme/exec")
    assert resolve_model_token(cc_model_to_token("sonnet"), "openrouter") == "acme/exec"
    monkeypatch.delenv("OPENROUTER_EXECUTION_MODEL")
    monkeypatch.setenv("OPENROUTER_MODEL", "acme/base")
    assert resolve_model_token(cc_model_to_token("sonnet"), "openrouter") == "acme/base"


@pytest.mark.parametrize("value,effort", [
    ("low", "low"), ("medium", "medium"), ("high", "high"), ("xhigh", "xhigh"),
    ("MAX", "max"), ("off", None), (None, None), ("turbo", None),
])
def test_effort_map_one_to_one(value, effort):
    assert cc_effort_to_ziro(value) == effort


def test_effort_values_are_valid_ziro_efforts():
    from ziro.core.config import VALID_REASONING_EFFORTS

    assert {"xhigh", "max"} <= set(VALID_REASONING_EFFORTS)
    for v in ("low", "medium", "high", "xhigh", "max"):
        assert cc_effort_to_ziro(v) in VALID_REASONING_EFFORTS
