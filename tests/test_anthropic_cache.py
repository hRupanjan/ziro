"""#208: cache markers on native Anthropic requests, read off the real ChatAnthropic payload. No network."""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import AsyncIterator, Iterator

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool

from ziro.core.retry import RetryConfig
from ziro.llm.cache import REQUEST_NOTE, CacheTtl
from ziro.llm.models import Connection, GenParams
from ziro.llm.providers.anthropic.adapter import AnthropicAdapter

CALL = [{"name": "ping", "args": {"q": "x"}, "id": "1"}]


@tool
def ping(q: str) -> str:
    """Ping."""
    return q


class Refused(Exception):
    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status_code = status


class Wire:
    """Stands where the bound client is: records the payload each call would send, refusing the first ones."""

    def __init__(self, adapter: AnthropicAdapter, refuse: list[Exception] | None = None) -> None:
        self.client, self.refuse = adapter.chat_client, list(refuse or [])
        self.payloads: list[dict] = []

    def _send(self, messages: list[BaseMessage], kw: dict[str, object]) -> None:
        self.payloads.append(self.client._get_request_payload(messages, **kw))
        if self.refuse:
            raise self.refuse.pop(0)

    def invoke(self, messages: list[BaseMessage], config: object = None, **kw: object) -> AIMessage:
        self._send(messages, kw)
        return AIMessage("ok")

    async def ainvoke(self, messages: list[BaseMessage], config: object = None, **kw: object) -> AIMessage:
        return self.invoke(messages, config, **kw)

    def stream(self, messages: list[BaseMessage], config: object = None, **kw: object) -> Iterator[AIMessageChunk]:
        self._send(messages, kw)
        yield AIMessageChunk(content="ok")

    async def astream(self, messages: list[BaseMessage], config: object = None, **kw: object) -> AsyncIterator[AIMessageChunk]:
        self._send(messages, kw)
        yield AIMessageChunk(content="ok")


def build(monkeypatch: pytest.MonkeyPatch, ttl: CacheTtl | None = "5m", model: str = "claude-haiku-4-5",
          base_url: str | None = None) -> AnthropicAdapter:
    monkeypatch.setattr("ziro.llm.cache.cache_ttl", lambda: ttl)
    return AnthropicAdapter.build(model=model, connection=Connection(api_key="k", base_url=base_url or ""),
                                  params=GenParams(max_tokens=100, temperature=0), retry_cfg=RetryConfig(enabled=False))


def wired(adapter: AnthropicAdapter, *refuse: Exception) -> Wire:
    wire = Wire(adapter, list(refuse))
    setattr(adapter, "_runnable", wire)
    return wire


def history() -> list[BaseMessage]:
    return [SystemMessage("sys"), HumanMessage("h"), AIMessage("", tool_calls=CALL), ToolMessage("r", tool_call_id="1"),
            HumanMessage("[Time left]", additional_kwargs={REQUEST_NOTE: True})]


def marks(payload: dict[str, object]) -> int:
    return json.dumps(payload, default=str).count("cache_control")


@pytest.mark.parametrize("ttl, want", [("5m", {"type": "ephemeral"}), ("1h", {"type": "ephemeral", "ttl": "1h"})])
def test_bound_call_marks_system_and_last_stable_message(monkeypatch, ttl, want) -> None:
    adapter = build(monkeypatch, ttl).bind_tools([ping])
    wire = wired(adapter)
    adapter.invoke(history())
    (payload,) = wire.payloads
    assert payload["system"][-1]["cache_control"] == want
    result, tail = payload["messages"][-1]["content"]
    assert result["type"] == "tool_result" and result["cache_control"] == want
    assert "[Time left]" in tail["text"] and "cache_control" not in tail
    assert marks(payload) == 2


def test_unbound_call_is_unmarked(monkeypatch) -> None:
    adapter = build(monkeypatch)
    wire = wired(adapter)
    adapter.invoke(history())
    assert marks(wire.payloads[0]) == 0


def test_disabled_is_unmarked(monkeypatch) -> None:
    adapter = build(monkeypatch, None).bind_tools([ping])
    wire = wired(adapter)
    adapter.invoke(history())
    assert marks(wire.payloads[0]) == 0


def test_a_prompt_that_is_not_a_message_list_passes_through(monkeypatch) -> None:
    adapter = build(monkeypatch).bind_tools([ping])
    wire = wired(adapter)
    adapter.invoke("hi")
    assert marks(wire.payloads[0]) == 0


def test_thinking_block_is_never_marked(monkeypatch) -> None:
    adapter = build(monkeypatch).bind_tools([ping])
    wire = wired(adapter)
    thinking = {"type": "thinking", "thinking": "hm", "signature": "s"}
    adapter.invoke([HumanMessage("h"), AIMessage([{"type": "text", "text": "answer"}, thinking])])
    text, thought = wire.payloads[0]["messages"][-1]["content"]
    assert text["cache_control"] == {"type": "ephemeral"} and "cache_control" not in thought
    assert marks(wire.payloads[0]) == 1


def test_input_messages_are_not_mutated(monkeypatch) -> None:
    adapter = build(monkeypatch).bind_tools([ping])
    wired(adapter)
    sent = [SystemMessage([{"type": "text", "text": "sys"}]), HumanMessage([{"type": "text", "text": "h"}])]
    before = copy.deepcopy(sent)
    adapter.invoke(sent)
    assert sent == before


REFUSALS = [
    Refused(400, "messages.1.content.0.cache_control: Extra inputs are not permitted"),
    Refused(422, "cache_control: unknown field"),
    Refused(400, "messages[0].content must be a string"),
]


@pytest.mark.parametrize("refusal", REFUSALS)
def test_rejected_marker_is_dropped_and_retried_once(monkeypatch, refusal) -> None:
    base = build(monkeypatch)
    adapter = base.bind_tools([ping])
    wire = wired(adapter, refusal)
    assert adapter.invoke(history()).content == "ok"
    adapter.invoke(history())
    assert [marks(p) for p in wire.payloads] == [2, 0, 0]
    again = base.bind_tools([ping])  # the agent node binds afresh on every call
    wire = wired(again)
    again.invoke(history())
    assert [marks(p) for p in wire.payloads] == [0]


def test_non_claude_model_on_an_anthropic_endpoint_is_marked(monkeypatch) -> None:
    adapter = build(monkeypatch, model="glm-x", base_url="http://gw").bind_tools([ping])
    wire = wired(adapter)
    adapter.invoke(history())
    assert marks(wire.payloads[0]) == 2


def test_repeated_temperature_refusal_surfaces(monkeypatch) -> None:
    adapter = build(monkeypatch)
    refusal = Refused(400, "temperature is not supported for this model")
    wire = wired(adapter, refusal, refusal)
    with pytest.raises(Refused):
        adapter.invoke(history())
    assert len(wire.payloads) == 2 and "temperature" not in wire.payloads[-1]


def test_disabled_thinking_refusal_never_drops_adaptive() -> None:
    adapter = AnthropicAdapter.build(model="claude-sonnet-5", connection=Connection(api_key="k"),
                                     params=GenParams(max_tokens=100, reasoning_effort="high"))
    wire = wired(adapter, Refused(400, "Thinking cannot be disabled for this model."))
    with pytest.raises(Refused):
        adapter.invoke(history())
    (payload,) = wire.payloads
    assert payload["thinking"] == {"type": "adaptive"} and payload["output_config"] == {"effort": "high"}


@pytest.mark.parametrize("refusal", [
    Refused(400, "prompt too long"),
    Refused(400, "temperature must be between 0 and 1"),
    Refused(400, "temperature is valid, but top_p is not supported"),
    Refused(422, "temperature is deprecated for this model"),
    Refused(400, "Thinking cannot be disabled for this model."),
])
def test_other_errors_are_not_retried(monkeypatch, refusal) -> None:
    adapter = build(monkeypatch).bind_tools([ping])
    wire = wired(adapter, Refused(400, "prompt is too long"))
    with pytest.raises(Refused):
        adapter.invoke(history())
    assert len(wire.payloads) == 1


@pytest.mark.parametrize("how", ["ainvoke", "stream", "astream"])
def test_stream_marks_and_retries_before_the_first_chunk(monkeypatch, how) -> None:
    adapter = build(monkeypatch).bind_tools([ping])
    wire = wired(adapter, REFUSALS[0])

    async def drain() -> list[BaseMessage]:
        return [c async for c in adapter.astream(history())]

    got = (asyncio.run(adapter.ainvoke(history())) if how == "ainvoke"
           else list(adapter.stream(history())) if how == "stream" else asyncio.run(drain()))
    assert got
    assert [marks(p) for p in wire.payloads] == [2, 0]


@pytest.mark.parametrize("refusal", [REFUSALS[0], Refused(400, "temperature is deprecated for this model")])
@pytest.mark.parametrize("how", ["stream", "astream"])
def test_a_failure_after_the_first_chunk_is_not_retried(monkeypatch, refusal, how) -> None:
    adapter = build(monkeypatch).bind_tools([ping])
    wire = wired(adapter)

    def broken(messages: list[BaseMessage], config: object = None, **kw: object) -> Iterator[AIMessageChunk]:
        wire._send(messages, kw)
        yield AIMessageChunk(content="o")
        raise refusal

    async def abroken(messages: list[BaseMessage], config: object = None, **kw: object) -> AsyncIterator[AIMessageChunk]:
        for chunk in broken(messages, config, **kw):
            yield chunk

    async def drain() -> None:
        async for _ in adapter.astream(history()):
            pass

    monkeypatch.setattr(wire, "stream", broken)
    monkeypatch.setattr(wire, "astream", abroken)
    with pytest.raises(Refused):
        if how == "stream":
            list(adapter.stream(history()))
        else:
            asyncio.run(drain())
    assert len(wire.payloads) == 1


# --- #209: tools the model may not call ---


def test_uncallable_payload(monkeypatch) -> None:
    adapter = build(monkeypatch)
    setattr(adapter, "_ziro_build", "b")
    bound = adapter.bind_tools_uncallable([ping])
    kwargs = getattr(bound.runnable, "kwargs")
    assert kwargs["tools"] == getattr(adapter.bind_tools([ping]).runnable, "kwargs")["tools"]
    assert kwargs["tool_choice"] == {"type": "none"}
    assert "tool_choice" not in getattr(adapter.bind_tools_uncallable([]).runnable, "kwargs")
    changed = {k for k in vars(bound) if vars(bound)[k] is not vars(adapter).get(k)}
    assert vars(bound).keys() == vars(adapter).keys() and changed <= {"_runnable", "_marks", "_uncallable"}


def test_uncallable_call_marks_only_the_system_block(monkeypatch) -> None:
    adapter = build(monkeypatch).bind_tools_uncallable([ping])
    wire = wired(adapter)
    adapter.invoke(history())
    assert marks(wire.payloads[0]) == 1 and "cache_control" in wire.payloads[0]["system"][-1]


def test_empty_bind_carries_no_marker(monkeypatch) -> None:
    adapter = build(monkeypatch).bind_tools([])
    wire = wired(adapter)
    adapter.invoke(history())
    assert marks(wire.payloads[0]) == 0
