"""Per-provider ordered subagent model list (env-driven, always >=1)."""

from __future__ import annotations


def test_subagent_models_parses_env_ordered(monkeypatch):
    import ziro.core.config as config

    monkeypatch.setenv("OPENROUTER_SUBAGENT_MODELS", "a/one, b/two ,c/three")
    assert config.subagent_models("openrouter") == ["a/one", "b/two", "c/three"]


def test_subagent_models_unset_falls_back_to_provider_default(monkeypatch):
    import ziro.core.config as config

    monkeypatch.delenv("ANTHROPIC_SUBAGENT_MODELS", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    assert config.subagent_models("anthropic") == ["claude-sonnet-5"]


def test_subagent_models_defaults_to_global_provider(monkeypatch):
    import ziro.core.config as config

    monkeypatch.setenv("ZIRO_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_SUBAGENT_MODELS", "x/y")
    assert config.subagent_models() == ["x/y"]  # provider=None → global default
