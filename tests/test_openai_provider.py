"""The native openai provider: registered, provider-of-model heuristic, and
connection resolver reads env at call time — mirrors test_anthropic_scaffold.py /
test_openrouter_catalog.py conventions."""

from __future__ import annotations


def test_openai_provider_registered():
    from ziro.llm.registry import available_providers, get_provider

    assert "openai" in available_providers()
    spec = get_provider("openai")
    assert spec.name == "openai"
    assert spec.stub is False


def test_openai_provider_of_model():
    from ziro.llm.capabilities import provider_of_model

    assert provider_of_model("gpt-4o") == "openai"
    assert provider_of_model("o3-mini") == "openai"


def test_openai_connection_reads_env(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example/v1")
    from ziro.llm.providers.openai.connection import OpenAIConnection

    conn = OpenAIConnection().resolve()
    assert conn.api_key == "sk-test"
    assert conn.base_url == "https://example/v1"
