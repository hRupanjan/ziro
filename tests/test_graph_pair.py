"""Background model calls must agree with the chat's provider and model."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

from langgraph.store.memory import InMemoryStore

from ziro.core.agent_profiles import AgentProfile
from ziro.graph.graph import _extraction_llm, build_graph
from ziro.memory.models import MemoryConfig, ModelRef


def test_build_graph_pairs_an_agent_pin_with_another_provider(monkeypatch):
    from ziro.llm import custom, registry

    host = "https://gateway.invalid/v1"
    spec = custom._spec_for("opencode-zen", {"base_url": host, "style": "anthropic"})
    monkeypatch.setitem(registry._PROVIDERS, "opencode-zen", spec)
    monkeypatch.setattr(custom, "get_secret", lambda *args: None)
    profile = AgentProfile("test", "", "", None, provider="anthropic", model="private-id")
    windows = []
    adapters = []

    def window(model, cfg, provider):
        windows.append((provider, model))
        return 200_000

    def adapter(provider, **kwargs):
        assert registry.get_provider(provider) is spec
        adapters.append((spec.connection.resolve().base_url, kwargs["model"]))
        return MagicMock()

    monkeypatch.setenv("OPENCODE_ZEN_MODEL", "claude-x")
    monkeypatch.setattr("ziro.compaction.window.resolve_context_window", window)
    monkeypatch.setattr("ziro.compaction.window.resolve_output_budget", lambda *a: 100)
    monkeypatch.setattr("ziro.llm.registry.build_adapter", adapter)
    build_graph(MagicMock(), InMemoryStore(), None, profile=profile, provider="opencode-zen")
    expected = ("opencode-zen", "claude-x")
    assert windows == [expected, expected]
    assert adapters == [(host, "claude-x")] * 3  # summary, reflection, extraction


def test_extraction_model_on_gateway(monkeypatch):
    profile = AgentProfile("test", "", "", None)
    monkeypatch.setattr("ziro.llm.registry.build_adapter", lambda p, **kw: (p, kw["model"]))
    cfg = MemoryConfig(extract_model=ModelRef(model="gpt-5"))
    assert _extraction_llm(profile, cfg, "chat", "opencode-zen") == ("opencode-zen", "gpt-5")
    assert _extraction_llm(profile, cfg, "chat", "anthropic") == ("openai", "gpt-5")


def test_title_checks_the_agent_pin_only_when_no_live_model(monkeypatch):
    from ziro.core.thread_titles import maybe_title_thread

    profile = AgentProfile("test", "", "", None, provider="anthropic", model="private-id")
    monkeypatch.setenv("OPENCODE_ZEN_MODEL", "fallback")
    monkeypatch.setattr("ziro.state.threads_index.load_index", lambda: {"t": {"title_source": "fallback"}})
    adapter = MagicMock(return_value=AsyncMock())
    monkeypatch.setattr("ziro.state.threads_index.set_title", MagicMock())
    monkeypatch.setattr("ziro.llm.registry.build_adapter", adapter)
    for model, expected in [(None, "fallback"), ("claude-x", "claude-x")]:
        asyncio.run(maybe_title_thread("t", profile, "q", "a", provider="opencode-zen", model=model))
        assert adapter.call_args.args == ("opencode-zen",)
        assert adapter.call_args.kwargs["model"] == expected
