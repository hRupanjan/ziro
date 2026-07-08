"""build_graph sizes the compaction window off the ACTIVE model/provider, not the pin."""

from __future__ import annotations


def test_build_graph_threads_active_provider_to_window(monkeypatch):
    import ziro.graph.graph as g

    seen = {}

    def _fake_resolve_window(model, cfg, provider=None):
        seen["model"] = model
        seen["provider"] = provider
        return 200_000

    monkeypatch.setattr("ziro.compaction.window.resolve_context_window", _fake_resolve_window)

    from ziro.core.agent_profiles import get_agent_profile
    profile = get_agent_profile("default")  # pins minimax/minimax-m3 (openrouter), no provider

    # Build with an ACTIVE anthropic pair overriding the pin.
    from ziro.memory.store import get_store
    with get_store() as store:
        import ziro.memory.checkpointer as cp  # noqa: F401
        # a minimal build: registry auto-built, no MCP. Only the window-sizing path matters.
        try:
            g.build_graph(object(), store, None, profile=profile,
                          model="claude-sonnet-5", provider="anthropic")
        except Exception:
            pass  # a bare object() llm may fail later wiring; we only assert the window call
    assert seen.get("model") == "claude-sonnet-5"
    assert seen.get("provider") == "anthropic"
