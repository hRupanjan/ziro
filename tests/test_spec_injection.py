"""Monorepo phase 3 — object-injection seams: a SpecProfile's BaseTool objects
reach the registry + LLM binding, and injected GuardrailBackend objects actually
gate the real compiled graph (no silent fallback to defaults)."""
from __future__ import annotations

from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.guardrails.models import GuardrailDecision
from ziro.profiles.spec_profile import SpecProfile
from ziro.spec import AgentSpec, Guardrails, ToolConfig


@tool
def echo(text: str) -> str:
    """Echo the input back."""
    return text


class _Verdict:
    def __init__(self, allowed: bool) -> None:
        self.allowed = allowed
        self.calls = 0

    def prepare_input(self, rule, text):
        return text

    def batch(self, inputs):
        self.calls += len(inputs)
        return [
            GuardrailDecision(allowed=self.allowed, reason="nope", category="custom")
            for _ in inputs
        ]


def _fake_llm():
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    return llm


CFG = {"configurable": {"thread_id": "t1", "user_id": "u1", "agent_id": "custom"}}


def _build(spec, llm, monkeypatch):
    import ziro.graph.graph as graph_mod
    from ziro.tools.bootstrap import build_local_registry

    monkeypatch.setattr(graph_mod, "_schedule_tool_index", lambda registry: None)
    store = InMemoryStore()
    profile = SpecProfile(spec)
    registry = build_local_registry(store, profile=profile)
    graph = graph_mod.build_graph(llm, store, MemorySaver(), registry=registry, profile=profile)
    return graph, registry


async def test_custom_tool_object_registered_and_bound(monkeypatch):
    llm = _fake_llm()
    spec = AgentSpec(name="tooling", tools=ToolConfig(core=(echo,)))
    graph, registry = _build(spec, llm, monkeypatch)

    assert "custom" in registry.namespaces()
    res = await graph.ainvoke({"messages": [HumanMessage(content="hi")]}, CFG)
    assert res["messages"][-1].content == "pong"
    bound = llm.bind_tools.call_args[0][0]
    assert any(getattr(t, "name", "") == "echo" for t in bound)


async def test_injected_input_backend_blocks_before_llm(monkeypatch):
    llm = _fake_llm()
    backend = _Verdict(allowed=False)
    spec = AgentSpec(name="guarded", guardrails=Guardrails(input=(backend,)))
    graph, _ = _build(spec, llm, monkeypatch)

    res = await graph.ainvoke({"messages": [HumanMessage(content="hello")]}, CFG)
    assert res["guardrail_blocked"] is True
    assert backend.calls == 1
    llm.invoke.assert_not_called()


async def test_injected_input_backend_allows_through(monkeypatch):
    llm = _fake_llm()
    backend = _Verdict(allowed=True)
    spec = AgentSpec(name="guarded", guardrails=Guardrails(input=(backend,)))
    graph, _ = _build(spec, llm, monkeypatch)

    res = await graph.ainvoke({"messages": [HumanMessage(content="hello")]}, CFG)
    assert res["guardrail_blocked"] is False
    assert backend.calls == 1
    assert res["messages"][-1].content == "pong"


def test_plain_profiles_unaffected():
    """AgentProfile has no extra_tool_entries/guardrail_backend_objects — the
    seams must no-op for it (getattr duck-typing, not isinstance)."""
    from ziro.core.agent_profiles import get_agent_profile

    profile = get_agent_profile("default")
    assert not hasattr(profile, "extra_tool_entries")
    assert not hasattr(profile, "guardrail_backend_objects")
