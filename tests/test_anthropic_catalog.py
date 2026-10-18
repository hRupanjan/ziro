"""Anthropic catalog — live /v1/models fetch + fallback."""

from __future__ import annotations

import pytest

from ziro.llm.providers.anthropic import catalog as cat


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(cat, "_MODELS", None)


def test_list_model_ids_parses_live_response(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")

    class _Resp:
        def raise_for_status(self): pass
        def json(self): return {"data": [{"id": "claude-sonnet-5"}, {"id": "claude-opus-4-8"}]}

    monkeypatch.setattr(cat, "_read_disk", lambda: None)
    monkeypatch.setattr(cat, "_write_disk", lambda m: None)
    monkeypatch.setattr("httpx.get", lambda *a, **k: _Resp())
    assert cat.list_model_ids() == ["claude-opus-4-8", "claude-sonnet-5"]


def test_list_model_ids_no_key_falls_back(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(cat, "_read_disk", lambda: None)
    ids = cat.list_model_ids()
    assert "claude-sonnet-5" in ids  # documented fallback keys


def test_capabilities_delegate():
    caps = cat.AnthropicCapabilities()
    assert caps.context_length("claude-sonnet-5") == 200_000
    assert caps.max_completion_tokens("claude-sonnet-5") == 64_000
    assert "image" in caps.input_modalities("claude-sonnet-5")
