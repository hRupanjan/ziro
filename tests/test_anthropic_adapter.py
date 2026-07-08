"""AnthropicAdapter over a faked ChatAnthropic."""

from __future__ import annotations

import langchain_anthropic
import pytest
from langchain_core.messages import AIMessage

from ziro.core.retry import RetryConfig
from ziro.llm.models import Connection, GenParams


class _FakeChatAnthropic:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.model = kwargs.get("model")

    def invoke(self, messages, config=None, **kw):
        return AIMessage(content="hi")

    def bind_tools(self, tools):
        return self

    def with_retry(self, **kwargs):
        # Real ChatAnthropic is a langchain_core Runnable and gets with_retry for
        # free; the fake needs its own no-op so apply_retry's default
        # (RetryConfig(enabled=True)) path — exercised by
        # test_llm_factory.py::test_build_adapter_anthropic, which doesn't pass
        # retry_cfg — has something to call.
        return self


@pytest.fixture(autouse=True)
def _fake(monkeypatch):
    monkeypatch.setattr(langchain_anthropic, "ChatAnthropic", _FakeChatAnthropic)


def _build(**params):
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter

    return AnthropicAdapter.build(
        model="claude-sonnet-5",
        connection=Connection(api_key="sk-ant"),
        params=GenParams(**params),
        retry_cfg=RetryConfig(enabled=False),
    )


def test_build_returns_adapter_and_forces_max_tokens():
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter

    adapter = _build()  # no max_tokens → catalog fallback (64000) for sonnet-5
    assert isinstance(adapter, AnthropicAdapter)
    assert adapter.chat_client.kwargs["max_tokens"] == 64_000


def test_reasoning_effort_maps_to_thinking_and_drops_temperature():
    adapter = _build(reasoning_effort="high", temperature=0.7, max_tokens=1000)
    kw = adapter.chat_client.kwargs
    assert kw["thinking"] == {"type": "enabled", "budget_tokens": 16384}
    assert kw["max_tokens"] > 16384          # bumped above the budget
    assert "temperature" not in kw           # dropped when thinking is on


def test_temperature_passes_when_no_thinking():
    adapter = _build(temperature=0.3, max_tokens=500)
    assert adapter.chat_client.kwargs["temperature"] == 0.3


def test_invoke_forwards():
    adapter = _build()
    assert adapter.invoke("hello").content == "hi"
