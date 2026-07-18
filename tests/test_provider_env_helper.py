"""provider_env() — resolves built-in PROVIDER_ENV entries and derives env var
names for dynamic custom provider labels (Task 3)."""

from __future__ import annotations


def test_provider_env_builtin():
    from ziro.state.env_store import provider_env

    assert provider_env("openrouter")["key"] == "OPENROUTER_API_KEY"


def test_provider_env_builtin_is_provider_env_entry():
    """A built-in resolves to the SAME dict PROVIDER_ENV holds (value-equal)."""
    from ziro.state.env_store import PROVIDER_ENV, provider_env

    assert provider_env("anthropic") == PROVIDER_ENV["anthropic"]
    assert provider_env("openai") == PROVIDER_ENV["openai"]


def test_provider_env_dynamic_label():
    from ziro.state.env_store import provider_env

    assert provider_env("acme") == {"key": "ACME_API_KEY", "model": "ACME_MODEL"}


def test_provider_env_label_with_dashes():
    from ziro.state.env_store import provider_env

    # labels are sanitized to valid env-var stems
    assert provider_env("my-corp")["key"] == "MY_CORP_API_KEY"
    assert provider_env("my-corp")["model"] == "MY_CORP_MODEL"
