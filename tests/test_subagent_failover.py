"""Subagent model failover: first candidate errors → next is used; all error → status=error."""

from __future__ import annotations

import pytest

from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, run_subagent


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
    def _fake_child_graph(agent_id, parent_rights, *, store, checkpointer, registry, provider, model):
        built.append((provider, model))
        # first model errors, the rest succeed
        return _Graph(model, boom=(model == "m/fail"))
    monkeypatch.setattr("ziro.subagents.orchestrator.get_child_graph", _fake_child_graph)
    monkeypatch.setattr("ziro.subagents.orchestrator.resolve_parent_rights", lambda *a, **k: set())
    monkeypatch.setattr("ziro.subagents.orchestrator._is_allowed_child", lambda *a, **k: True)
    monkeypatch.setattr("ziro.subagents.orchestrator.get_subagent_profile",
                        lambda aid: type("P", (), {"skills": []})())
    monkeypatch.setattr("ziro.subagents.orchestrator._persist_transcript", lambda *a, **k: None)
    return built


async def test_failover_to_second_model(_wire, monkeypatch):
    monkeypatch.setattr("ziro.core.config.subagent_models", lambda prov: ["m/fail", "m/ok"])
    ctx = SpawnContext(llm=None, store=object(), checkpointer=None, registry=object(), parent_core=[])
    cfg = {"configurable": {"thread_id": "t", "provider": "openrouter"}}
    res = await run_subagent("scout", "do it", state={}, config=cfg,
                             spawn_ctx=ctx, policy=SpawnPolicy())
    assert res.status == "completed"
    assert "m/ok" in res.summary            # the second model produced the answer
    assert _wire == [("openrouter", "m/fail"), ("openrouter", "m/ok")]


async def test_all_models_fail_returns_error(_wire, monkeypatch):
    monkeypatch.setattr("ziro.core.config.subagent_models", lambda prov: ["m/fail", "m/fail"])
    ctx = SpawnContext(llm=None, store=object(), checkpointer=None, registry=object(), parent_core=[])
    cfg = {"configurable": {"thread_id": "t", "provider": "openrouter"}}
    res = await run_subagent("scout", "do it", state={}, config=cfg,
                             spawn_ctx=ctx, policy=SpawnPolicy())
    assert res.status == "error"
