"""A reply cut off at the output limit gets a bigger budget, and OpenRouter host routing."""

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from ziro.llm import capabilities, registry
from ziro.llm.providers.openrouter import catalog


@pytest.fixture
def openrouter(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.delenv("OPENROUTER_PROVIDER", raising=False)
    monkeypatch.setattr(catalog, "supports_parameter", lambda m, p: True)


def test_budget_doubles_up_to_the_model_cap(openrouter, monkeypatch):
    monkeypatch.setattr(capabilities, "get_max_completion_tokens", lambda m, p=None: 50000)
    a = registry.build_adapter("openrouter", model="x/y", max_tokens=16000, reasoning_effort="high")
    b = registry.raise_max_tokens_adapter(a)
    assert b is not None and b.chat_model.max_tokens == 32000
    assert b._ziro_build.reasoning_effort == "high"  # only the budget changes
    c = registry.raise_max_tokens_adapter(b)
    assert c is not None and c.chat_model.max_tokens == 50000  # clamped to the cap
    assert registry.raise_max_tokens_adapter(c) is None  # nothing left to give


def test_no_budget_means_nothing_to_raise(openrouter):
    assert registry.raise_max_tokens_adapter(registry.build_adapter("openrouter", model="x/y")) is None


def test_host_routing_is_sent_as_the_provider_field(openrouter, monkeypatch):
    monkeypatch.setenv("OPENROUTER_PROVIDER", '{"ignore": ["Cohere"]}')
    a = registry.build_adapter("openrouter", model="x/y", reasoning_effort="low")
    assert a.chat_model.extra_body == {"reasoning": {"effort": "low"}, "provider": {"ignore": ["Cohere"]}}


@pytest.mark.parametrize("raw", ["not json", '["Cohere"]'])
def test_bad_host_routing_fails_loudly(openrouter, monkeypatch, raw):
    monkeypatch.setenv("OPENROUTER_PROVIDER", raw)
    with pytest.raises(ValueError, match="OPENROUTER_PROVIDER"):
        registry.build_adapter("openrouter", model="x/y")


def test_agent_node_retries_a_cut_off_reply_with_a_bigger_budget(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    import ziro.graph.nodes as nodes_mod
    from tests.test_nodes import _make_config, _make_node

    monkeypatch.setattr(nodes_mod.time, "sleep", lambda _s: None)
    node, fake_llm = _make_node(nodes_mod, tmp_path)
    fake_llm.invoke.return_value = AIMessage(content="", response_metadata={"finish_reason": "length"})
    bigger = fake_llm.__class__()
    bigger.bind_tools.return_value = bigger
    bigger.invoke.return_value = AIMessage(content="answer")
    seen = []
    monkeypatch.setattr(registry, "raise_max_tokens_adapter", lambda a: seen.append(a) or bigger)

    out = node({"messages": [HumanMessage(content="hi")], "active_tools": []}, _make_config())

    assert seen == [fake_llm] and fake_llm.invoke.call_count == 1 and bigger.invoke.call_count == 1
    assert out["messages"][-1].content == "answer"


def test_agent_node_resends_unchanged_for_other_empty_replies(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    import ziro.graph.nodes as nodes_mod
    from tests.test_nodes import _make_config, _make_node

    monkeypatch.setattr(nodes_mod.time, "sleep", lambda _s: None)
    node, fake_llm = _make_node(nodes_mod, tmp_path)
    fake_llm.invoke.side_effect = [AIMessage(content="", response_metadata={"finish_reason": "error"}),
                                   AIMessage(content="ok")]
    monkeypatch.setattr(registry, "raise_max_tokens_adapter", lambda a: pytest.fail("not a length cut-off"))
    node({"messages": [HumanMessage(content="hi")], "active_tools": []}, _make_config())
    assert fake_llm.invoke.call_count == 2
