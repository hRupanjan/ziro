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
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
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


def test_tier_env_var_sanitizes_custom_label():
    from ziro.state.env_store import tier_env_var

    assert tier_env_var("openrouter-team", "planning") == "OPENROUTER_TEAM_PLANNING_MODEL"
    assert tier_env_var("openrouter", "fast_execution") == "OPENROUTER_FAST_EXECUTION_MODEL"
    assert tier_env_var("anthropic", "planning") == "ANTHROPIC_PLANNING_MODEL"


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


def _register_custom_acme() -> dict:
    """Register a throwaway 'acme' custom provider into the REAL registry
    ``_PROVIDERS`` dict (mirrors the acme-leak-safe pattern in
    test_custom_providers.py::test_registry_picks_up_custom_provider). Returns
    its {"key", "model"} env names, with its entry in this home's file. Caller MUST pop "acme" from
    ``registry._PROVIDERS`` in a ``finally`` so the label never leaks into the
    process-global registry across tests."""
    import ziro.llm.registry as registry
    from ziro.llm.custom import CustomCapabilities, save_custom_provider
    from ziro.llm.models import ProviderSpec
    from ziro.state.env_store import provider_env

    class _DummyConnection:
        def resolve(self, secret_store=None):  # pragma: no cover - never called in these tests
            raise NotImplementedError

    save_custom_provider("acme", style="openai", base_url="", headers={}, models=["acme-model"])
    env = provider_env("acme")
    registry._PROVIDERS["acme"] = ProviderSpec(
        name="acme",
        adapter_loader=lambda: (_ for _ in ()).throw(NotImplementedError()),
        capabilities=CustomCapabilities(
            label="acme", style="openai", base_url="", headers={}, models=["acme-model"]
        ),
        connection=_DummyConnection(),
        stub=False,
    )
    return env


def test_default_provider_accepts_registered_custom_label(user_home, monkeypatch):
    """A custom provider registered into ziro.llm.registry._PROVIDERS (Task 4)
    must be treated as a known/valid label by default_provider() — not silently
    demoted to openrouter."""
    import ziro.llm.registry as registry
    from ziro.state import env_store

    assert "acme" not in registry._PROVIDERS
    env = _register_custom_acme()
    try:
        monkeypatch.setenv("ZIRO_LLM_PROVIDER", "acme")
        assert env_store.default_provider() == "acme"
    finally:
        registry._PROVIDERS.pop("acme", None)
        monkeypatch.delenv(env["key"], raising=False)


def test_resolve_api_key_reads_custom_label_env_var(user_home, monkeypatch):
    """resolve_api_key()/api_key_present() for a custom label must read that
    label's derived ``<LABEL>_API_KEY`` var (via provider_env), not
    OPENROUTER_API_KEY, and must not KeyError on a provider absent from the
    static PROVIDER_ENV table."""
    import ziro.llm.registry as registry
    from ziro.state import env_store

    assert "acme" not in registry._PROVIDERS
    env = _register_custom_acme()
    try:
        monkeypatch.setenv("ZIRO_LLM_PROVIDER", "acme")
        assert env_store.resolve_api_key() == ""
        assert env_store.api_key_present() is False
        monkeypatch.setenv(env["key"], "sk-acme")
        assert env_store.resolve_api_key() == "sk-acme"
        assert env_store.api_key_present() is True
    finally:
        registry._PROVIDERS.pop("acme", None)
        monkeypatch.delenv(env["key"], raising=False)


def test_default_provider_builtin_behavior_unchanged(user_home, monkeypatch):
    """Built-in / unknown-label behavior must stay byte-identical: explicit
    openrouter stays openrouter, and a garbage label still falls back to
    openrouter (never crashes, never resolves to a bogus provider)."""
    from ziro.state import env_store

    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "openrouter")
    assert env_store.default_provider() == "openrouter"

    monkeypatch.delenv("ZIRO_LLM_PROVIDER", raising=False)
    assert env_store.default_provider() == "openrouter"

    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "totally-bogus-label")
    assert env_store.default_provider() == "openrouter"


def test_default_provider_follows_the_key_that_is_set(monkeypatch):
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.core.config import get_default_provider, missing_provider_key

    for var in ("ZIRO_LLM_PROVIDER", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    assert get_default_provider() == "openrouter"
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    assert get_default_provider() == "openai"
    # no built-in agent pins a provider, so one key of any provider is enough
    for agent in ("default", "researcher"):
        assert get_agent_profile(agent).provider is None
        assert missing_provider_key(agent) is None
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    assert get_default_provider() == "openrouter"
    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "anthropic")  # an explicit choice always wins
    assert get_default_provider() == "anthropic"


def test_default_provider_reads_only_the_agents_own_store(monkeypatch):
    from ziro.core.config import get_default_provider

    class Store:
        def get(self, name):
            return "x" if name == "ANTHROPIC_API_KEY" else None

        def names(self):
            return ["ANTHROPIC_API_KEY"]

    monkeypatch.delenv("ZIRO_LLM_PROVIDER", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    assert get_default_provider(Store()) == "anthropic"
