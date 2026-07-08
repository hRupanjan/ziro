"""ChatSession provider parity: /model threads its provider; /agent resolves the pair."""

from __future__ import annotations


def test_rebuild_for_model_threads_provider(monkeypatch):
    import app.commands.session as s

    captured = {}
    def _fake_get_llm(model, **kw):
        captured["model"] = model
        captured["provider"] = kw.get("provider")
        return object()
    monkeypatch.setattr("ziro.core.config.get_llm", _fake_get_llm)
    # stub the graph rebuild machinery the method calls after building the llm
    monkeypatch.setattr(s, "build_graph", lambda *a, **k: object())
    monkeypatch.setattr("ziro.tools.bootstrap.register_subagent_tools", lambda *a, **k: None)
    monkeypatch.setattr("ziro.state.threads_index.set_thread_llm", lambda *a, **k: None)

    sess = s.ChatSession.__new__(s.ChatSession)  # bypass full __init__
    # minimal attrs the method touches:
    sess.profile = _FakeProfile()
    sess.reasoning_effort = None
    sess.tool_registry = object()
    sess.store = sess.checkpointer = None
    sess.thread_id = "u_default_aa11"
    sess.active_provider = None
    sess._make_config = lambda: {}

    import asyncio
    asyncio.run(sess.rebuild_for_model("claude-opus-4-8"))
    assert captured["provider"] == "anthropic"   # inferred from the model id + threaded
    assert sess.active_model == "claude-opus-4-8"
    assert sess.active_provider == "anthropic"


class _FakeProfile:
    provider = None
    model = "minimax/minimax-m3"
    def load_compaction_config(self):
        from ziro.compaction.models import CompactionConfig
        return CompactionConfig()
    def load_retry_config(self):
        from ziro.core.retry import RetryConfig
        return RetryConfig(enabled=False)
    def load_tool_policy(self):
        return {"core_tools": []}
