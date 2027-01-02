"""#223 subagent-routing follow-ups: the checked pair is the pair that runs,
``requires:`` holds for the model actually used, a routed child passes its
provider down, and two config warnings say what to fix once."""

from __future__ import annotations

import logging

import pytest
from loguru import logger

import ziro.core.config  # noqa: F401  (import loads .env; must run before setenv/delenv)
from ziro.core.agent_models import ToolPolicy
from ziro.llm.capabilities import ModelCapabilities
from ziro.llm.providers.openrouter import catalog
from ziro.llm.providers.openrouter.catalog import ModelSpec
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, run_subagent
from ziro.subagents.routes import Route
from ziro.tools.registry import ToolRegistry

_FULL = frozenset({"tools", "reasoning", "image_url"})


class _Graph:
    def __init__(self, model, seen):
        self.model, self.seen = model, seen

    async def ainvoke(self, state, config, **_kw):
        from langchain_core.messages import AIMessage

        self.seen.append(config)
        if self.model.endswith("/fail"):
            raise RuntimeError(f"model {self.model} unavailable")
        return {"messages": [AIMessage(content=f"done by {self.model}")]}


@pytest.fixture
def wire(monkeypatch):
    """``(built, configs, profile)``: every (provider, model) a child graph was
    built for, every child config, and the child profile to adjust."""
    monkeypatch.setattr(catalog, "_CATALOG", {
        "o/plan": ModelSpec("o/plan", 200000, 8192, _FULL),
        "o/other": ModelSpec("o/other", 200000, 8192, _FULL),
        "v/fail": ModelSpec("v/fail", 200000, 8192, _FULL),
        "o/blind": ModelSpec("o/blind", None, None, frozenset({"tools"})),
        "o/notools": ModelSpec("o/notools", 200000, 8192, frozenset({"reasoning", "image_url"})),
    })
    built: list[tuple[str, str]] = []
    configs: list[dict] = []

    def _fake_child_graph(agent_id, parent_rights, *, provider, model, **kw):
        built.append((provider, model))
        return _Graph(model, configs)

    profile = type("P", (), {"skills": [], "model": None, "reasoning_effort": None, "requires": (), "load_tool_policy": lambda self: ToolPolicy()})()
    monkeypatch.setattr("ziro.subagents.orchestrator.get_child_graph", _fake_child_graph)
    monkeypatch.setattr("ziro.subagents.orchestrator.resolve_parent_rights", lambda *a, **k: set())
    monkeypatch.setattr("ziro.subagents.orchestrator._is_allowed_child", lambda *a, **k: True)
    monkeypatch.setattr("ziro.subagents.orchestrator.get_subagent_profile", lambda aid: profile)
    monkeypatch.setattr("ziro.subagents.orchestrator._persist_transcript", lambda *a, **k: None)
    return built, configs, profile


def _ctx():
    return SpawnContext(llm=None, store=object(), checkpointer=None, registry=ToolRegistry(), parent_core=[])


def _caps():
    return ModelCapabilities(vision=True, reasoning=True, tools=True, long_context=True,
                             context_length=200000, max_output=8192, sources={})


def _cfg():
    return {"configurable": {"thread_id": "t", "provider": "openrouter"}}


async def test_routed_child_runs_on_the_checked_model_even_if_the_tier_moved(wire, monkeypatch):
    """Item 1: a queued child starts after its route was checked. If the tier
    is re-pointed in between, the child still runs the checked pair."""
    built, _, _ = wire
    checked = Route("openrouter", "planning", "o/plan", _caps())
    monkeypatch.setenv("OPENROUTER_PLANNING_MODEL", "o/other")   # moved after the check
    res = await run_subagent("scout", "t", state={}, config=_cfg(), spawn_ctx=_ctx(),
                             policy=SpawnPolicy(), route=checked)
    assert res.status == "completed"
    assert built == [("openrouter", "o/plan")]
    assert res.model == "o/plan"


async def test_failover_never_lands_on_a_model_missing_requires(wire, monkeypatch):
    """Item 2: the first candidate has vision, the fallback does not. When the
    first fails, the child must not fail over onto the blind model."""
    built, _, profile = wire
    profile.requires = ("vision",)
    monkeypatch.setattr("ziro.subagents.orchestrator.resolve_subagent_run_config",
                        lambda *a, **k: (["v/fail", "o/blind"], None))
    res = await run_subagent("scout", "t", state={}, config=_cfg(), spawn_ctx=_ctx(), policy=SpawnPolicy())
    assert ("openrouter", "o/blind") not in built
    assert res.status != "completed"


async def test_no_candidate_meets_requires_is_refused_before_any_build(wire, monkeypatch):
    built, _, profile = wire
    profile.requires = ("vision",)
    monkeypatch.setattr("ziro.subagents.orchestrator.resolve_subagent_run_config",
                        lambda *a, **k: (["o/blind"], None))
    res = await run_subagent("scout", "t", state={}, config=_cfg(), spawn_ctx=_ctx(), policy=SpawnPolicy())
    assert built == []
    assert res.status == "denied"
    assert "vision" in res.summary


@pytest.mark.parametrize("fallback", ["o/blind", "o/notools"])
async def test_failover_with_effort_never_lands_on_a_model_the_check_would_refuse(wire, monkeypatch, fallback):
    """With no route the tool checks effort and tools on the first candidate only. When it fails,
    the child must not fail over onto a model without reasoning or without tools (#223)."""
    built, _, _ = wire
    monkeypatch.setattr("ziro.subagents.orchestrator.resolve_subagent_run_config",
                        lambda *a, **k: (["v/fail", fallback], "high"))
    res = await run_subagent("scout", "t", state={}, config=_cfg(), spawn_ctx=_ctx(), policy=SpawnPolicy(),
                             effort="high")
    assert ("openrouter", fallback) not in built
    assert res.status != "completed"


async def test_effort_off_may_fail_over_onto_a_model_without_reasoning(wire, monkeypatch):
    built, _, _ = wire
    monkeypatch.setattr("ziro.subagents.orchestrator.resolve_subagent_run_config",
                        lambda *a, **k: (["v/fail", "o/blind"], "off"))
    res = await run_subagent("scout", "t", state={}, config=_cfg(), spawn_ctx=_ctx(), policy=SpawnPolicy(),
                             effort="off")
    assert res.status == "completed" and res.model == "o/blind"


async def test_no_candidate_passes_the_effort_check_is_refused_before_any_build(wire, monkeypatch):
    built, _, _ = wire
    monkeypatch.setattr("ziro.subagents.orchestrator.resolve_subagent_run_config",
                        lambda *a, **k: (["o/blind"], "high"))
    res = await run_subagent("scout", "t", state={}, config=_cfg(), spawn_ctx=_ctx(), policy=SpawnPolicy(),
                             effort="high")
    assert built == []
    assert res.status == "denied"


async def test_spawn_checks_requires_against_the_model_that_will_run(monkeypatch):
    """Item 2, tool side: the first fallback lacks vision but a later one has
    it. The spawn is allowed, and the check names the model that will run."""
    from types import SimpleNamespace

    from langgraph.store.memory import InMemoryStore

    from ziro.subagents import orchestrator
    from ziro.subagents import tool as subtool

    monkeypatch.setattr(catalog, "_CATALOG", {
        "o/blind": ModelSpec("o/blind", None, None, frozenset({"tools"})),
        "o/plan": ModelSpec("o/plan", 200000, 8192, _FULL),
    })
    monkeypatch.setattr(orchestrator, "_child_profile", lambda aid, subs: SimpleNamespace(
        requires=("vision",), model=None, reasoning_effort=None, force_background=False))
    monkeypatch.setattr(orchestrator, "resolve_subagent_run_config", lambda *a, **k: (["o/blind", "o/plan"], None))
    ctx = SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None, registry=ToolRegistry())
    out = subtool._check_route("seer", None, None, {"configurable": {"provider": "openrouter"}}, ctx, SpawnPolicy())
    assert isinstance(out, Route)
    assert out.model == "o/plan"


async def test_routed_child_passes_its_provider_to_its_own_children(wire, monkeypatch):
    """Item 3: a grandchild spawned by a routed child resolves on the routed
    child's provider, which it reads from ``configurable["provider"]``."""
    _, configs, _ = wire
    route = Route("anthropic", "planning", "claude-opus-4-8", _caps())
    await run_subagent("scout", "t", state={}, config=_cfg(), spawn_ctx=_ctx(),
                       policy=SpawnPolicy(), route=route)
    assert configs[0]["configurable"]["provider"] == "anthropic"


async def test_grandchild_of_a_routed_child_stays_on_the_checked_pair(wire, monkeypatch):
    """Review: policy allows only ``anthropic:fast_execution``. A grandchild the
    routed child spawns with no route must not reach another anthropic tier."""
    from ziro.subagents.models import RoutingPolicy

    built, configs, _ = wire
    monkeypatch.setenv("ANTHROPIC_EXECUTION_MODEL", "claude-big")
    policy = SpawnPolicy(max_depth=2, routing=RoutingPolicy(
        allowed_providers=["anthropic"], allowed_tiers=["fast_execution"]))
    route = Route("anthropic", "fast_execution", "claude-small", _caps())
    await run_subagent("scout", "t", state={}, config=_cfg(), spawn_ctx=_ctx(), policy=policy, route=route)
    child_cfg = {"configurable": {**configs[0]["configurable"], "thread_id": "t::sub::scout::1::m0"}}
    res = await run_subagent("scout", "t", state={}, config=child_cfg, spawn_ctx=_ctx(), policy=policy)
    assert res.status == "completed"
    assert built == [("anthropic", "claude-small"), ("anthropic", "claude-small")]


def test_grandchild_spawn_checks_the_inherited_route_model(monkeypatch):
    """Tool side of the above: with no route of its own, the grandchild runs its
    parent's checked model, so ``requires:`` is checked on that model."""
    from types import SimpleNamespace

    from ziro.subagents import orchestrator
    from ziro.subagents import tool as subtool

    monkeypatch.setattr(catalog, "_CATALOG", {
        "o/blind": ModelSpec("o/blind", None, None, frozenset({"tools"})),
        "o/plan": ModelSpec("o/plan", 200000, 8192, _FULL),
    })
    monkeypatch.setattr(orchestrator, "_child_profile", lambda aid, subs: SimpleNamespace(
        requires=("vision",), model=None, reasoning_effort=None, force_background=False))
    monkeypatch.setattr(orchestrator, "resolve_subagent_run_config", lambda *a, **k: (["o/plan"], None))
    blind = Route("openrouter", "fast_execution", "o/blind", ModelCapabilities(
        vision=None, reasoning=None, tools=True, long_context=None, context_length=None, max_output=None, sources={}))
    cfg = {"configurable": {"provider": "openrouter", "route": blind}}
    out = subtool._check_route("seer", None, None, cfg, None, SpawnPolicy())
    assert isinstance(out, str) and "o/blind" in out


async def test_unrouted_child_passes_the_parent_provider_down(wire):
    _, configs, _ = wire
    await run_subagent("scout", "t", state={}, config=_cfg(), spawn_ctx=_ctx(), policy=SpawnPolicy())
    assert configs[0]["configurable"]["provider"] == "openrouter"


def test_unknown_requires_warns_once_per_key(caplog):
    """Item 4: profiles are rebuilt often; the same typo warns once."""
    from ziro.core.agent_profiles import subagent_profile

    caplog.set_level(logging.WARNING)
    for _ in range(3):
        subagent_profile("seer-223", {"requires": ["vision", "vison"]})
    hits = [r for r in caplog.records if "unknown requires" in r.getMessage()]
    assert len(hits) == 1
    assert "vison" in hits[0].getMessage()


def test_hyphen_form_tier_key_warns_with_the_expected_name(monkeypatch):
    """Item 5: ``OPENROUTER-TEAM_PLANNING_MODEL`` (the name before custom labels were sanitised) must not
    be silently ignored: a warning names ``OPENROUTER_TEAM_PLANNING_MODEL``."""
    from ziro.llm.model_tiers import resolve_tier_model

    monkeypatch.delenv("OPENROUTER_TEAM_PLANNING_MODEL", raising=False)
    monkeypatch.setenv("OPENROUTER-TEAM_PLANNING_MODEL", "o/plan")
    seen: list[str] = []
    sink = logger.add(lambda m: seen.append(str(m)), level="WARNING", format="{message}")
    try:
        resolve_tier_model("planning", "openrouter-team")
        resolve_tier_model("planning", "openrouter-team")
    finally:
        logger.remove(sink)
    hits = [m for m in seen if "OPENROUTER-TEAM_PLANNING_MODEL" in m]
    assert len(hits) == 1
    assert "OPENROUTER_TEAM_PLANNING_MODEL" in hits[0]
