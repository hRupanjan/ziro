"""The OpenRouter connection resolver reads env at call time."""

from __future__ import annotations

from ziro.llm.providers.openrouter.connection import OpenRouterConnection


def test_resolve_reads_key_at_call_time(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "key-1")
    resolver = OpenRouterConnection()
    assert resolver.resolve().api_key == "key-1"
    monkeypatch.setenv("OPENROUTER_API_KEY", "key-2")
    assert resolver.resolve().api_key == "key-2"  # re-read, not frozen at import


def test_resolve_base_url_and_headers():
    from ziro.core.config import OPENROUTER_BASE_URL

    conn = OpenRouterConnection().resolve()
    assert conn.base_url == OPENROUTER_BASE_URL
    assert "HTTP-Referer" in conn.headers
