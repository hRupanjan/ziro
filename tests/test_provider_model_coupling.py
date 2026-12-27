"""Provider↔model coupling: inference backstop + compatible_model + get_agent_llm."""

from __future__ import annotations


def test_provider_of_model_infers_vendor():
    from ziro.llm.capabilities import provider_of_model

    assert provider_of_model("minimax/minimax-m3") == "openrouter"
    assert provider_of_model("anthropic/claude-sonnet-5") == "openrouter"  # OR proxy form
    assert provider_of_model("claude-sonnet-5") == "anthropic"
    assert provider_of_model("Claude-Opus-4-8") == "anthropic"  # case-insensitive
    assert provider_of_model("some-unknown-id") is None
    assert provider_of_model("") is None


def test_compatible_model_keeps_pin_when_it_matches(monkeypatch):
    import ziro.core.config as config

    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    # pin belongs to the provider → kept
    assert config.compatible_model("minimax/minimax-m3", "openrouter") == "minimax/minimax-m3"
    # unknown-vendor pin → kept (we don't override an explicit-looking id)
    assert config.compatible_model("mystery", "openrouter") == "mystery"
    # pin belongs to a DIFFERENT provider → provider default instead (the bug fix)
    assert config.compatible_model("minimax/minimax-m3", "anthropic") == "claude-sonnet-5"
    # no pin → provider default
    assert config.compatible_model(None, "anthropic") == "claude-sonnet-5"


def test_get_agent_llm_pins_incompatible_model_falls_back(monkeypatch):
    import ziro.core.config as config

    captured = {}

    def _fake_get_llm(model, **kw):
        captured["model"] = model
        captured["provider"] = kw.get("provider")
        return object()

    monkeypatch.setattr(config, "get_llm", _fake_get_llm)
    monkeypatch.setattr(config, "get_default_provider", lambda *_: "anthropic")
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)

    class _Profile:
        provider = None
        model = "minimax/minimax-m3"  # an OpenRouter model, but default provider is anthropic
        reasoning_effort = None
        def load_compaction_config(self):
            from ziro.compaction.models import CompactionConfig
            return CompactionConfig()
        def load_retry_config(self):
            from ziro.core.retry import RetryConfig
            return RetryConfig(enabled=False)

    config.get_agent_llm(_Profile())
    assert captured["provider"] == "anthropic"
    assert captured["model"] == "claude-sonnet-5"  # NOT minimax — the coupling backstop


def test_thread_llm_roundtrip(tmp_path, monkeypatch):
    from ziro.state import threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")

    assert ti.thread_llm("u_default_abcd1234") == (None, None)   # unset → default-following
    ti.set_thread_llm("u_default_abcd1234", "anthropic", "claude-sonnet-5")
    assert ti.thread_llm("u_default_abcd1234") == ("anthropic", "claude-sonnet-5")
    # record_turn keeps the stored pair while filling user/agent/flavour
    ti.record_turn("u_default_abcd1234", "u", "default", "hello", flavour=None)
    assert ti.thread_llm("u_default_abcd1234") == ("anthropic", "claude-sonnet-5")
    # namespaced (subagent/job) threads are never indexed
    ti.set_thread_llm("u_default_abcd1234::sub::scout::1", "anthropic", "x")
    assert ti.thread_llm("u_default_abcd1234::sub::scout::1") == (None, None)


def test_set_thread_llm_creates_flavour_aware_entry(tmp_path, monkeypatch):
    from ziro.state import threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    # a pre-first-turn switch must not create a "legacy" (flavour-less) entry that
    # _migrate_legacy_index would later archive.
    ti.set_thread_llm("u_default_ffff0000", "anthropic", "claude-sonnet-5")
    entry = ti.load_index()["u_default_ffff0000"]
    assert "flavour" in entry   # flavour key present → not seen as pre-flavour legacy


def test_compatible_model_resolves_tier_token(monkeypatch):
    import ziro.core.config as config

    monkeypatch.setenv("OPENROUTER_EXECUTION_MODEL", "openrouter/exec-model")
    monkeypatch.setenv("ANTHROPIC_EXECUTION_MODEL", "claude-exec-model")
    assert config.compatible_model("${EXECUTION_MODEL}", "openrouter") == "openrouter/exec-model"
    assert config.compatible_model("${EXECUTION_MODEL}", "anthropic") == "claude-exec-model"


def test_compatible_model_tier_token_unset_collapses_to_provider_default(monkeypatch):
    import ziro.core.config as config

    monkeypatch.delenv("ANTHROPIC_PLANNING_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    assert config.compatible_model("${PLANNING_MODEL}", "anthropic") == "claude-sonnet-5"
