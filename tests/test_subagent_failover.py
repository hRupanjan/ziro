"""Subagent model failover: first candidate errors → next is used; all error → status=error."""

from __future__ import annotations

import pytest

from ziro.core.agent_models import ToolPolicy
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, run_subagent
from ziro.tools.registry import ToolRegistry


class _Graph:
    def __init__(self, model, boom): self.model, self.boom = model, boom
    async def ainvoke(self, state, config, **_kw):
        if self.boom:
            raise RuntimeError(f"model {self.model} unavailable")
        from langchain_core.messages import AIMessage
        return {"messages": [AIMessage(content=f"done by {self.model}")]}


@pytest.fixture
def _wire(monkeypatch):
    built = []
    def _fake_child_graph(agent_id, parent_rights, *, store, checkpointer, registry,
                          provider, model, reasoning_effort=None, subagents=None, headless=True,
                          agent_shell=False, **_hooks):
        built.append((provider, model))
        # first model errors, the rest succeed
        return _Graph(model, boom=(model == "m/fail"))
    monkeypatch.setattr("ziro.subagents.orchestrator.get_child_graph", _fake_child_graph)
    monkeypatch.setattr("ziro.subagents.orchestrator.resolve_parent_rights", lambda *a, **k: set())
    monkeypatch.setattr("ziro.subagents.orchestrator._is_allowed_child", lambda *a, **k: True)
    monkeypatch.setattr("ziro.subagents.orchestrator.get_subagent_profile",
                        lambda aid: type("P", (), {"skills": [], "model": None, "reasoning_effort": None, "load_tool_policy": lambda self: ToolPolicy()})())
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
    monkeypatch.setattr("ziro.core.config.get_default_provider", lambda *_: "anthropic")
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


def _caps():
    from ziro.llm.capabilities import ModelCapabilities

    return ModelCapabilities(
        vision=True, reasoning=True, tools=True, long_context=True,
        context_length=200000, max_output=8192, sources={},
    )


def _ctx():
    return SpawnContext(llm=None, store=object(), checkpointer=None, registry=ToolRegistry(), parent_core=[])


async def test_route_runs_on_route_provider(_wire, monkeypatch):
    from ziro.subagents.routes import Route

    monkeypatch.setenv("ANTHROPIC_PLANNING_MODEL", "claude-opus-4-8")
    cfg = {"configurable": {"thread_id": "t", "provider": "openrouter"}}
    res = await run_subagent("scout", "do it", state={}, config=cfg, spawn_ctx=_ctx(),
                             policy=SpawnPolicy(),
                             route=Route("anthropic", "planning", "claude-opus-4-8", _caps()))
    assert res.status == "completed"
    assert _wire == [("anthropic", "claude-opus-4-8")]
    assert res.chosen_by == "parent"
    assert res.route == "anthropic:planning"
    assert res.model == "claude-opus-4-8"


async def test_two_routes_run_concurrently_on_two_providers(_wire, monkeypatch):
    import asyncio

    from langchain_core.messages import AIMessage

    from ziro.subagents.orchestrator import run_subagents
    from ziro.subagents.routes import Route

    monkeypatch.setenv("ANTHROPIC_PLANNING_MODEL", "claude-opus-4-8")
    monkeypatch.setenv("OPENROUTER_TEAM_EXECUTION_MODEL", "openai/gpt-6")
    monkeypatch.setenv("OPENROUTER_EXECUTION_MODEL", "o/exec")

    started: list[str] = []
    both = asyncio.Event()

    class _Sync:
        def __init__(self, model): self.model = model
        async def ainvoke(self, state, config, **_kw):
            started.append(self.model)
            if len(started) == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 1)   # each waits for the other's start
            return {"messages": [AIMessage(content=f"done by {self.model}")]}

    def _fake_child_graph(agent_id, parent_rights, *, provider, model, **kw):
        _wire.append((provider, model))
        return _Sync(model)

    monkeypatch.setattr("ziro.subagents.orchestrator.get_child_graph", _fake_child_graph)
    cfg = {"configurable": {"thread_id": "t", "provider": "openrouter"}}
    caps = _caps()
    r_anthropic = Route("anthropic", "planning", "claude-opus-4-8", caps)
    r_team = Route("openrouter-team", "execution", "openai/gpt-6", caps)
    res = await run_subagents(
        [{"agent_id": "scout", "task": "a", "route": r_anthropic},
         {"agent_id": "scout", "task": "b", "route": r_team}],
        state={}, config=cfg, spawn_ctx=_ctx(), policy=SpawnPolicy(),
    )
    assert [r.status for r in res] == ["completed", "completed"]
    assert set(_wire) == {("anthropic", "claude-opus-4-8"), ("openrouter-team", "openai/gpt-6")}

    _wire.clear(); started.clear(); both.clear()
    r_or = Route("openrouter", "execution", "o/exec", caps)
    res = await run_subagents(
        [{"agent_id": "scout", "task": "a", "route": r_or},
         {"agent_id": "scout", "task": "b", "route": r_team}],
        state={}, config=cfg, spawn_ctx=_ctx(), policy=SpawnPolicy(),
    )
    assert [r.status for r in res] == ["completed", "completed"]
    assert {p for p, _ in _wire} == {"openrouter", "openrouter-team"}


async def test_no_route_result_unchanged(_wire, monkeypatch):
    monkeypatch.setattr(
        "ziro.subagents.orchestrator.resolve_subagent_run_config",
        lambda *a, **k: (["m/fail", "m/ok"], None),
    )
    cfg = {"configurable": {"thread_id": "t", "provider": "openrouter"}}
    res = await run_subagent("scout", "do it", state={}, config=cfg,
                             spawn_ctx=_ctx(), policy=SpawnPolicy())
    assert res.chosen_by == "default"
    assert res.route is None
