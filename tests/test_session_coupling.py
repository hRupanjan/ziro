"""ChatSession provider parity: /model threads its provider; /agent resolves the pair."""

from __future__ import annotations

from ziro.core.agent_models import ToolPolicy


def test_rebuild_for_model_threads_provider(monkeypatch):
    import ziro_cli.commands.session as s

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


def test_switch_thread_rebuilds_when_stored_pair_differs(monkeypatch):
    """/thread <id> onto a thread with a DIFFERENT sticky (provider, model) must
    rebind the live llm/graph, not just the display fields (the REPL-parity gap
    this closes — mirrors TurnRunner.switch_thread's conditional light rebind)."""
    import ziro_cli.commands.session as s

    captured = {}
    def _fake_get_llm(model, **kw):
        captured["model"] = model
        captured["provider"] = kw.get("provider")
        return object()
    monkeypatch.setattr("ziro.core.config.get_llm", _fake_get_llm)
    monkeypatch.setattr(s, "build_graph", lambda *a, **k: object())
    monkeypatch.setattr("ziro.tools.bootstrap.register_subagent_tools", lambda *a, **k: None)
    monkeypatch.setattr("ziro.subagents.orchestrator.SpawnContext", lambda **kw: object())
    monkeypatch.setattr(
        "ziro.state.threads_index.thread_llm",
        lambda thread_id: ("anthropic", "claude-opus-4-8"),
    )

    sess = s.ChatSession.__new__(s.ChatSession)  # bypass full __init__
    sess.profile = _FakeProfile()
    sess.reasoning_effort = None
    sess.tool_registry = object()  # sentinel — non-None is all switch_thread checks
    sess.store = sess.checkpointer = None
    sess.thread_id = "u_default_aa11"
    sess.active_provider = "openrouter"
    sess.active_model = "minimax/minimax-m3"
    sess._make_config = lambda: {}

    sess.switch_thread("u_default_bb22")
    sess.pending_coro.close()  # C2: skip the queued MCP re-sync in this unit test

    assert sess.thread_id == "u_default_bb22"
    assert sess.active_provider == "anthropic"
    assert sess.active_model == "claude-opus-4-8"
    # the rebuild actually happened, not just the display fields
    assert captured["provider"] == "anthropic"
    assert captured["model"] == "claude-opus-4-8"


def test_switch_thread_no_rebuild_when_stored_pair_matches_current(monkeypatch):
    """The inverse: a thread whose stored pair EQUALS the session's current pair
    is a config-only swap — no needless llm/graph rebuild."""
    import ziro_cli.commands.session as s

    calls: list = []
    def _fake_get_llm(model, **kw):
        calls.append((model, kw.get("provider")))
        return object()
    monkeypatch.setattr("ziro.core.config.get_llm", _fake_get_llm)
    monkeypatch.setattr(s, "build_graph", lambda *a, **k: object())
    monkeypatch.setattr("ziro.tools.bootstrap.register_subagent_tools", lambda *a, **k: None)
    monkeypatch.setattr(
        "ziro.state.threads_index.thread_llm",
        lambda thread_id: ("openrouter", "minimax/minimax-m3"),
    )

    sess = s.ChatSession.__new__(s.ChatSession)
    sess.profile = _FakeProfile()
    sess.reasoning_effort = None
    sess.tool_registry = object()
    sess.store = sess.checkpointer = None
    sess.thread_id = "u_default_aa11"
    sess.active_provider = "openrouter"
    sess.active_model = "minimax/minimax-m3"
    sess._make_config = lambda: {}

    sess.switch_thread("u_default_cc33")
    sess.pending_coro.close()  # C2: skip the queued MCP re-sync in this unit test

    assert sess.thread_id == "u_default_cc33"
    assert sess.active_provider == "openrouter"
    assert sess.active_model == "minimax/minimax-m3"
    assert calls == []  # no rebuild triggered


def test_make_config_carries_active_provider():
    """SF-Task 2: _make_config's configurable carries the session's live
    active_provider, so run_subagent (SF-Task 3) can read it and hand it down
    to a spawned child instead of the child pinning its own default."""
    import ziro_cli.commands.session as s

    sess = s.ChatSession.__new__(s.ChatSession)  # bypass full __init__
    sess.profile = _FakeProfile()
    sess.user_id = "u1"
    sess.thread_id = "u1_default_aa11"
    sess.flavour = None
    sess.langfuse_handler = None
    sess.active_provider = "anthropic"

    cfg = sess._make_config()

    assert cfg["configurable"]["provider"] == sess.active_provider == "anthropic"


class _FakeProfile:
    provider = None
    model = "minimax/minimax-m3"
    agent_id = "default"
    def load_compaction_config(self):
        from ziro.compaction.models import CompactionConfig
        return CompactionConfig()
    def load_retry_config(self):
        from ziro.core.retry import RetryConfig
        return RetryConfig(enabled=False)
    def load_tool_policy(self):
        return ToolPolicy()
