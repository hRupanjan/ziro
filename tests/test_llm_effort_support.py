from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from ziro.llm import capabilities as caps
from ziro.llm.registry import EFFORT_ORDER, clamp_effort


@pytest.fixture(autouse=True)
def _clean():
    caps.reset_rejections()
    yield
    caps.reset_rejections()


def test_every_adapter_declares_supported_efforts():
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter
    from ziro.llm.providers.openai.adapter import OpenAIAdapter
    from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter

    assert AnthropicAdapter.supported_efforts("claude-opus-5") >= {"xhigh", "max", "off"}
    assert OpenrouterAdapter.supported_efforts("x/y") == frozenset({"off", "low", "medium", "high", "xhigh"})
    assert OpenAIAdapter.supported_efforts("gpt-5") == frozenset({"off", "low", "medium", "high"})


def test_clamp_lowers_to_highest_supported_and_logs_once(monkeypatch):
    from ziro.llm import registry

    logged: list[str] = []
    registry._CLAMP_LOGGED.clear()
    monkeypatch.setattr(registry.logger, "info", lambda msg, *a: logged.append(msg.format(*a)))
    sup = frozenset({"off", "low", "medium", "high"})
    assert clamp_effort("max", sup, provider="openai", model="m") == "high"
    assert clamp_effort("max", sup, provider="openai", model="m") == "high"
    assert clamp_effort("xhigh", frozenset({"off", "low", "medium", "high", "xhigh"}), provider="p", model="m") == "xhigh"
    assert len(logged) == 1 and "max" in logged[0] and "high" in logged[0]
    for passthrough in (None, "", "off", "turbo"):
        assert clamp_effort(passthrough, sup, provider="openai", model="m") == passthrough
    assert EFFORT_ORDER == ("low", "medium", "high", "xhigh", "max")


def test_clamp_skips_rejected_levels():
    caps.mark_rejected("m", "anthropic", {"effort:max"})
    sup = frozenset({"off", "low", "medium", "high", "xhigh", "max"})
    assert clamp_effort("max", sup, provider="anthropic", model="m") == "xhigh"
    assert caps.effort_rejected("m", "anthropic", "max") and not caps.effort_rejected("m", "anthropic", "xhigh")


def test_build_adapter_applies_clamp_and_records_build(monkeypatch):
    from ziro.llm import registry
    from ziro.llm.providers.openrouter import catalog

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setattr(catalog, "supports_parameter", lambda m, p: True)
    a = registry.build_adapter("openrouter", model="x/y", reasoning_effort="max")
    assert a.chat_model.extra_body == {"reasoning": {"effort": "xhigh"}}
    assert a._ziro_build.reasoning_effort == "xhigh" and a._ziro_build.model == "x/y"
    lower = registry.lower_effort_adapter(a)
    assert lower is not None and lower.chat_model.extra_body == {"reasoning": {"effort": "high"}}
    assert caps.effort_rejected("x/y", "openrouter", "xhigh")


def test_low_effort_rejection_rebuilds_with_reasoning_off(monkeypatch):
    from ziro.llm import registry
    from ziro.llm.providers.openrouter import catalog

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setattr(catalog, "supports_parameter", lambda m, p: True)
    adapter = registry.build_adapter("openrouter", model="x/y", reasoning_effort="low")
    lowered = registry.lower_effort_adapter(adapter)
    assert lowered is not None
    assert lowered._ziro_build.reasoning_effort == "off"
    assert lowered.chat_model.extra_body is None


class _BadEffort(Exception):
    status_code = 400


def test_agent_node_retries_one_effort_level_lower(monkeypatch):
    monkeypatch.setattr("ziro.io.media_filter.input_modalities", lambda m, p, t=None: None)
    from langgraph.store.memory import InMemoryStore

    from ziro.graph.nodes import make_agent_node
    from ziro.llm import registry
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    from ziro.tools.registry import ToolRegistry

    first, second = MagicMock(), MagicMock()
    for m in (first, second):
        m.bind_tools.return_value = m
        m.with_retry.return_value = m
    first.invoke.side_effect = _BadEffort("reasoning.effort 'max' is not supported for this model")
    second.invoke.return_value = AIMessage(content="ok")
    calls: list = []
    monkeypatch.setattr(registry, "lower_effort_adapter", lambda a, thread=None: calls.append(a) or second)
    node = make_agent_node(first, ToolRegistry(), [], [], InMemoryStore(),
                           profile=SpecProfile(AgentSpec(name="t", system_prompt="s")), model="m", provider="openai")
    out = node({"messages": [HumanMessage("hi")], "turn_notices": []}, {"configurable": {"thread_id": "t"}})
    assert out["messages"][-1].content == "ok" and calls == [first]
    node({"messages": [HumanMessage("again")], "turn_notices": []}, {"configurable": {"thread_id": "t"}})
    assert first.invoke.call_count == 1 and second.invoke.call_count == 2


@pytest.mark.parametrize("message", ["max_tokens too large", "reasoning_content must be passed back"])
def test_non_effort_bad_request_is_not_an_effort_fallback(monkeypatch, message):
    monkeypatch.setattr("ziro.io.media_filter.input_modalities", lambda m, p, t=None: None)
    from langgraph.store.memory import InMemoryStore

    from ziro.graph.nodes import make_agent_node
    from ziro.llm import registry
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    from ziro.tools.registry import ToolRegistry

    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.invoke.side_effect = _BadEffort(message)
    monkeypatch.setattr(registry, "lower_effort_adapter", lambda a, thread=None: pytest.fail("not an effort error"))
    node = make_agent_node(llm, ToolRegistry(), [], [], InMemoryStore(),
                           profile=SpecProfile(AgentSpec(name="t", system_prompt="s")), model="m", provider="openai")
    with pytest.raises(_BadEffort):
        node({"messages": [HumanMessage("hi")], "turn_notices": []}, {"configurable": {"thread_id": "t"}})


def test_think_accepts_xhigh_and_max(monkeypatch):
    from types import SimpleNamespace

    from ziro_cli.commands.builtins import _think

    monkeypatch.setattr("ziro.llm.providers.openrouter.catalog.supports_parameter", lambda m, p: True)

    out: list[str] = []
    s = SimpleNamespace(reasoning_effort=None, active_model="anthropic/claude-x", active_provider="openrouter", profile=SimpleNamespace(model=None),
                        pending_coro=None, rebuild_for_effort=lambda e: e)
    _think(s, "max", SimpleNamespace(print=lambda *a, **k: out.append(str(a[0]))))  # type: ignore[arg-type]
    assert s.pending_coro == "max" and not any("Unknown effort" in line for line in out)
