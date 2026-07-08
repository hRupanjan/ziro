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
