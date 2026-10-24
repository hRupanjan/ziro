"""Subagent model failover: first candidate errors → next is used; all error → status=error."""

from __future__ import annotations

import pytest

from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, run_subagent
from ziro.tools.registry import ToolRegistry


class _Graph:
    def __init__(self, model, boom): self.model, self.boom = model, boom
    async def ainvoke(self, state, config):
        if self.boom:
            raise RuntimeError(f"model {self.model} unavailable")
        from langchain_core.messages import AIMessage
        return {"messages": [AIMessage(content=f"done by {self.model}")]}


@pytest.fixture
def _wire(monkeypatch):
    built = []
    def _fake_child_graph(agent_id, parent_rights, *, store, checkpointer, registry,
                          provider, model, reasoning_effort=None, subagents=None, headless=True,
                          agent_shell=False):
        built.append((provider, model))
        # first model errors, the rest succeed
        return _Graph(model, boom=(model == "m/fail"))
    monkeypatch.setattr("ziro.subagents.orchestrator.get_child_graph", _fake_child_graph)
    monkeypatch.setattr("ziro.subagents.orchestrator.resolve_parent_rights", lambda *a, **k: set())
    monkeypatch.setattr("ziro.subagents.orchestrator._is_allowed_child", lambda *a, **k: True)
    monkeypatch.setattr("ziro.subagents.orchestrator.get_subagent_profile",
                        lambda aid: type("P", (), {"skills": [], "model": None, "reasoning_effort": None})())
    monkeypatch.setattr("ziro.subagents.orchestrator._persist_transcript", lambda *a, **k: None)
    return built


async def test_failover_to_second_model(_wire, monkeypatch):
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.resolve_subagent_run_config",
        lambda *a, **k: (["m/fail", "m/ok"], None),
    )
    ctx = SpawnContext(llm=None, store=object(), checkpointer=None, registry=ToolRegistry(), parent_core=[])
    cfg = {"configurable": {"thread_id": "t", "provider": "openrouter"}}
    res = await run_subagent("scout", "do it", state={}, config=cfg,
                             spawn_ctx=ctx, policy=SpawnPolicy())
    assert res.status == "completed"
    assert "m/ok" in res.summary            # the second model produced the answer
    assert _wire == [("openrouter", "m/fail"), ("openrouter", "m/ok")]


async def test_all_models_fail_returns_error(_wire, monkeypatch):
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.resolve_subagent_run_config",
        lambda *a, **k: (["m/fail", "m/fail"], None),
    )
    ctx = SpawnContext(llm=None, store=object(), checkpointer=None, registry=ToolRegistry(), parent_core=[])
    cfg = {"configurable": {"thread_id": "t", "provider": "openrouter"}}
    res = await run_subagent("scout", "do it", state={}, config=cfg,
                             spawn_ctx=ctx, policy=SpawnPolicy())
    assert res.status == "error"


async def test_provider_round_trips_from_a_real_runner_config(_wire, monkeypatch):
    """End-to-end wire: the provider key ``TurnRunner._build_config`` WRITES is the
    same key ``run_subagent`` READS. Uses a REAL runner config (not a hand-built
    dict), with the runner's active provider deliberately DIFFERENT from the global
    default — so a one-sided rename of the ``"provider"`` key would fall through to
    the default and fail this assertion, even though the per-side unit tests (which
    each hardcode ``"provider"``) would still pass."""
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda: "anthropic")
    monkeypatch.setattr("ziro.core.config.get_default_model", lambda p=None: "x/default")
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.resolve_subagent_run_config",
        lambda *a, **k: (["m/ok"], None),
    )
    monkeypatch.setattr("ziro.state.threads_index.thread_llm", lambda tid: (None, None))

    from ziro.io.attachments import AttachmentConfig
    from ziro.runtime.runner import TurnRunner

    class _P:
        agent_id = "default"; enabled = True; provider = None; model = None
        reasoning_effort = None
        def load_attachment_config(self):
            return AttachmentConfig()

        def load_fs_config(self):
            from ziro.fs.models import FsConfig

            return FsConfig()

    # A provider OVERRIDE → active_provider ("openrouter") ≠ get_default_provider() ("anthropic").
    r = TurnRunner("u", agent=None, thread_id="u_default_zz", interactive=True,
                   provider="openrouter", profile=_P())
    assert r.active_provider == "openrouter"
    cfg = r._build_config()  # the REAL session config the graph runs under

    ctx = SpawnContext(llm=None, store=object(), checkpointer=None, registry=ToolRegistry(), parent_core=[])
    res = await run_subagent("scout", "do it", state={}, config=cfg,
                             spawn_ctx=ctx, policy=SpawnPolicy())
    assert res.status == "completed"
    # The child graph was built on the provider READ from the runner's real config —
    # "openrouter", NOT the "anthropic" default fallback → the two sides are wired.
    assert _wire == [("openrouter", "m/ok")]
