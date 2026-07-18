"""Provider→env mapping + provider-aware key presence."""

from __future__ import annotations

import pytest


@pytest.fixture()
def user_home(tmp_path, monkeypatch):
    """Isolate env from project .env files and real environment."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)
    # Clear any keys that might be in the actual environment
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ZIRO_LLM_PROVIDER", raising=False)
    return tmp_path / "home"


def test_provider_env_mapping():
    from ziro.state.env_store import PROVIDER_ENV

    assert PROVIDER_ENV["openrouter"] == {"key": "OPENROUTER_API_KEY", "model": "OPENROUTER_MODEL"}
    assert PROVIDER_ENV["anthropic"] == {"key": "ANTHROPIC_API_KEY", "model": "ANTHROPIC_MODEL"}


def test_api_key_present_defaults_to_ziro_provider(user_home, monkeypatch):
    from ziro.state import env_store

    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "anthropic")
    assert env_store.api_key_present() is False
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    assert env_store.api_key_present() is True
    # explicit provider arg overrides the default-provider env
    assert env_store.api_key_present("openrouter") is False


def test_api_key_present_unknown_provider_falls_back_to_openrouter(user_home, monkeypatch):
    from ziro.state import env_store

    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "bogus")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or")
    assert env_store.api_key_present() is True  # bogus → openrouter


def test_tier_env_var_is_derived():
    from ziro.state.env_store import tier_env_var

    assert tier_env_var("openrouter", "planning") == "OPENROUTER_PLANNING_MODEL"
    assert tier_env_var("openrouter", "execution") == "OPENROUTER_EXECUTION_MODEL"
    assert tier_env_var("anthropic", "fast_execution") == "ANTHROPIC_FAST_EXECUTION_MODEL"


def test_model_tiers_constant():
    from ziro.state.env_store import MODEL_TIERS

    assert MODEL_TIERS == ("planning", "execution", "fast_execution")


def test_user_env_keys_includes_generated_tier_vars():
    from ziro.state.env_store import USER_ENV_KEYS

    assert "OPENROUTER_PLANNING_MODEL" in USER_ENV_KEYS
    assert "OPENROUTER_EXECUTION_MODEL" in USER_ENV_KEYS
    assert "OPENROUTER_FAST_EXECUTION_MODEL" in USER_ENV_KEYS
    assert "ANTHROPIC_PLANNING_MODEL" in USER_ENV_KEYS
    assert "ANTHROPIC_EXECUTION_MODEL" in USER_ENV_KEYS
    assert "ANTHROPIC_FAST_EXECUTION_MODEL" in USER_ENV_KEYS
    # base keys still present, unchanged
    assert "OPENROUTER_MODEL" in USER_ENV_KEYS
    assert "DATABASE_URL" in USER_ENV_KEYS


def test_user_env_keys_includes_openai():
    """Base key/model entries are derived from PROVIDER_ENV (not hardcoded
    literals), so a shipped provider like openai is automatically covered."""
    from ziro.state.env_store import USER_ENV_KEYS

    assert "OPENAI_API_KEY" in USER_ENV_KEYS
    assert "OPENAI_MODEL" in USER_ENV_KEYS
    # existing built-ins still present
    assert "OPENROUTER_API_KEY" in USER_ENV_KEYS
    assert "OPENROUTER_MODEL" in USER_ENV_KEYS
    assert "ANTHROPIC_API_KEY" in USER_ENV_KEYS
    assert "ANTHROPIC_MODEL" in USER_ENV_KEYS


def test_provider_env_mapping_unchanged():
    """PROVIDER_ENV keeps its original 2-key shape — tier vars are DERIVED via
    tier_env_var(), never added as extra keys here."""
    from ziro.state.env_store import PROVIDER_ENV

    assert PROVIDER_ENV["openrouter"] == {"key": "OPENROUTER_API_KEY", "model": "OPENROUTER_MODEL"}
    assert PROVIDER_ENV["anthropic"] == {"key": "ANTHROPIC_API_KEY", "model": "ANTHROPIC_MODEL"}
