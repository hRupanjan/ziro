"""TurnRunner provider↔model coupling (resolution + switches + persistence)."""

from __future__ import annotations

import asyncio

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

    def load_fs_config(self):
        from ziro.fs.models import FsConfig
        return FsConfig()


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


def test_switch_provider_pairs_default_model_and_persists_globally(monkeypatch):
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "openrouter")
    monkeypatch.setattr("ziro.core.config.get_default_model", lambda p=None: "claude-sonnet-5")
    saved: dict[str, str] = {}
    monkeypatch.setattr("ziro.state.env_store.persist_env",
                        lambda updates, **kw: saved.update(updates))
    # A provider switch must NOT pin the current thread — it goes global.
    monkeypatch.setattr("ziro.state.threads_index.set_thread_llm",
                        lambda *a, **k: pytest.fail("provider switch pinned the thread"))
    r = _runner(monkeypatch)
    r._rebuild_graph = lambda: None  # avoid a real graph build
    import asyncio
    asyncio.run(r.switch_provider("anthropic"))
    assert (r.active_provider, r.active_model) == ("anthropic", "claude-sonnet-5")
    # Persisted to the user env (global), keyed for the new provider.
    assert saved["ZIRO_LLM_PROVIDER"] == "anthropic"
    assert saved["ANTHROPIC_MODEL"] == "claude-sonnet-5"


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


def test_make_human_uses_active_provider_not_profile_provider(monkeypatch):
    """Regression: make_human used to thread self.profile.provider (the
    UNRESOLVED per-agent pin) into build_human_message instead of
    self.active_provider (resolved live by _resolve_provider_model on every
    build/switch). An explicit anthropic model choice on an agent that pins no
    provider (profile.provider is None) makes the two diverge — active_provider
    is "anthropic", profile.provider is still None/openrouter-default — and the
    multimodal gate must consult the RESOLVED provider's catalog, not the pin."""
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "openrouter")
    r = _runner(monkeypatch, model="claude-opus-4-8")
    assert r.profile.provider is None
    assert r.active_provider == "anthropic"  # resolved via provider_of_model, not profile.provider

    captured: dict = {}

    def fake_build_human_message(text, paths, model, cfg, provider=None):
        captured["provider"] = provider
        from langchain_core.messages import HumanMessage
        return HumanMessage(content=text)

    monkeypatch.setattr("ziro.runtime.runner.build_human_message", fake_build_human_message)
    r.make_human("hi", None)
    assert captured["provider"] == r.active_provider == "anthropic"


def test_switch_agent_keeps_explicit_model_override(monkeypatch):
    """The load-bearing "thread choice overrides pin" invariant across an
    in-thread /agent switch: an explicit /model choice on the thread must
    survive a switch to an agent with its own, different model pin — the new
    agent's pin is only the default for a FRESH thread, never a live override."""
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "openrouter")
    monkeypatch.setattr("ziro.state.threads_index.set_thread_llm", lambda tid, prov, mdl: None)
    r = _runner(monkeypatch, model="claude-opus-4-8")
    assert r.model_override == "claude-opus-4-8"

    async def fake_rebuild():
        return None

    monkeypatch.setattr(r, "_rebuild", fake_rebuild)

    class _OtherProfile:
        agent_id = "other"
        enabled = True
        provider = None
        model = "minimax/minimax-m3"  # this agent's OWN pin — must not replace the thread's choice
        reasoning_effort = None
        def load_attachment_config(self):
            from ziro.io.attachments import AttachmentConfig
            return AttachmentConfig()

        def load_fs_config(self):
            from ziro.fs.models import FsConfig
            return FsConfig()

    monkeypatch.setattr("ziro.core.agent_profiles.get_agent_profile",
                        lambda agent_id: _OtherProfile())

    asyncio.run(r.switch_agent("other"))

    assert r.profile.agent_id == "other"          # the switch itself did happen
    assert r.model_override == "claude-opus-4-8"  # but the thread's explicit choice survived
    assert r.active_model == "claude-opus-4-8"


def test_build_config_carries_active_provider(monkeypatch):
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "anthropic")
    monkeypatch.setattr("ziro.core.config.get_default_model", lambda p=None: "claude-sonnet-5")
    r = _runner(monkeypatch)  # the file's helper; default agent, no override
    cfg = r._build_config()
    assert cfg["configurable"]["provider"] == r.active_provider
