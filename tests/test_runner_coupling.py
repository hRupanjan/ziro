"""TurnRunner provider↔model coupling (resolution + switches + persistence)."""

from __future__ import annotations

import pytest

from ziro.runtime.runner import TurnRunner


class _Profile:
    agent_id = "default"
    enabled = True
    provider = None
    model = "minimax/minimax-m3"   # OpenRouter pin, no provider pinned
    reasoning_effort = None
    def load_attachment_config(self):
        from ziro.io.attachments import AttachmentConfig
        return AttachmentConfig()


def _runner(monkeypatch, **kw):
    # no thread storage by default
    monkeypatch.setattr("ziro.state.threads_index.thread_llm", lambda tid: (None, None))
    return TurnRunner("u", agent=None, thread_id="u_default_aaaa1111",
                      interactive=True, profile=_Profile(), **kw)


def test_resolve_provider_first_incompatible_pin(monkeypatch):
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "anthropic")
    monkeypatch.setattr("ziro.core.config.get_default_model", lambda p=None: "claude-sonnet-5")
    r = _runner(monkeypatch)
    # provider-first: anthropic default + OpenRouter pin → provider default, NOT the pin
    assert r._resolve_provider_model() == ("anthropic", "claude-sonnet-5")
    assert (r.active_provider, r.active_model) == ("anthropic", "claude-sonnet-5")


def test_resolve_keeps_compatible_pin(monkeypatch):
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "openrouter")
    r = _runner(monkeypatch)
    assert r._resolve_provider_model() == ("openrouter", "minimax/minimax-m3")


def test_explicit_model_carries_its_provider(monkeypatch):
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "openrouter")
    r = _runner(monkeypatch, model="claude-opus-4-8")
    # an explicit model overrides the pin AND carries its provider
    assert r._resolve_provider_model() == ("anthropic", "claude-opus-4-8")


def test_switch_provider_pairs_default_model_and_persists(monkeypatch):
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "openrouter")
    monkeypatch.setattr("ziro.core.config.get_default_model", lambda p=None: "claude-sonnet-5")
    saved = {}
    monkeypatch.setattr("ziro.state.threads_index.set_thread_llm",
                        lambda tid, prov, mdl: saved.update(tid=tid, prov=prov, mdl=mdl))
    r = _runner(monkeypatch)
    r._rebuild_graph = lambda: None  # avoid a real graph build
    import asyncio
    asyncio.run(r.switch_provider("anthropic"))
    assert (r.active_provider, r.active_model) == ("anthropic", "claude-sonnet-5")
    assert (saved["prov"], saved["mdl"]) == ("anthropic", "claude-sonnet-5")


def test_switch_thread_restores_stored_pair(monkeypatch):
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "openrouter")
    r = _runner(monkeypatch)
    r._registry = object()
    r._rebuild_graph = lambda: None
    r._build_config = lambda: {}
    monkeypatch.setattr("ziro.state.threads_index.thread_llm",
                        lambda tid: ("anthropic", "claude-sonnet-5"))
    r.switch_thread("u_default_bbbb2222")
    assert (r.active_provider, r.active_model) == ("anthropic", "claude-sonnet-5")
