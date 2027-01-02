"""#208: cache markers for Claude models on OpenRouter, read off the request body. No network."""

from __future__ import annotations

import json

import httpx
import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

from ziro.core.retry import RetryConfig
from ziro.llm.cache import REQUEST_NOTE, CacheTtl
from ziro.llm.models import Connection, GenParams
from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter
from ziro.llm.providers.openrouter.caching_chat import OpenRouterChatOpenAI

CLAUDE = "anthropic/claude-haiku-4.5"
MARK = {"type": "ephemeral"}


@tool
def ping(q: str) -> str:
    """Ping."""
    return q


def build(monkeypatch: pytest.MonkeyPatch, model: str = CLAUDE, ttl: CacheTtl | None = "5m",
          refuse: str = "") -> tuple[OpenrouterAdapter, list[httpx.Request]]:
    monkeypatch.setattr("ziro.llm.cache.cache_ttl", lambda: ttl)
    adapter = OpenrouterAdapter.build(model=model, connection=Connection(api_key="k", base_url="http://or/v1", headers={}),
                                      params=GenParams(), retry_cfg=RetryConfig(enabled=False))
    seen: list[httpx.Request] = []

    def handle(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if refuse and b"cache_control" in req.content:
            return httpx.Response(400, json={"error": {"message": refuse}})
        if json.loads(req.content).get("stream"):
            chunk = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m",
                     "choices": [{"index": 0, "delta": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]}
            return httpx.Response(200, content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode(),
                                  headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={
            "id": "x", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]})

    adapter.chat_model.client._client._client = httpx.Client(transport=httpx.MockTransport(handle))
    return adapter, seen


def body(req: httpx.Request) -> dict:
    return json.loads(req.content)


def marks(req: httpx.Request) -> int:
    return req.content.count(b"cache_control")


def history() -> list[BaseMessage]:
    return [SystemMessage("sys"), HumanMessage("h"),
            AIMessage("", tool_calls=[{"name": "ping", "args": {"q": "x"}, "id": "1"}]), ToolMessage("r", tool_call_id="1"),
            HumanMessage("[Time left]", additional_kwargs={REQUEST_NOTE: True})]


@pytest.mark.parametrize("how", ["invoke", "stream"])
def test_claude_payload_is_marked(monkeypatch, how) -> None:
    adapter, seen = build(monkeypatch)
    bound = adapter.bind_tools([ping])
    sent = history()
    before = [m.model_copy(deep=True) for m in sent]
    bound.invoke(sent) if how == "invoke" else list(bound.stream(sent))
    msgs = body(seen[0])["messages"]
    assert msgs[0]["content"] == [{"type": "text", "text": "sys", "cache_control": MARK}]
    assert msgs[3]["role"] == "tool"
    assert msgs[3]["content"] == [{"type": "text", "text": "r", "cache_control": MARK}]
    assert msgs[-1]["content"] == "[Time left]"
    assert marks(seen[0]) == 2
    assert sent == before


@pytest.mark.parametrize("model", ["openai/x", "google/x", "qwen/x"])
def test_non_claude_uses_uncached_openrouter_chat_and_no_marker(monkeypatch, model) -> None:
    adapter, seen = build(monkeypatch, model)
    assert type(adapter.chat_model) is OpenRouterChatOpenAI
    adapter.bind_tools([ping]).invoke(history())
    assert marks(seen[0]) == 0


def test_disabled_uses_uncached_openrouter_chat(monkeypatch) -> None:
    adapter, seen = build(monkeypatch, ttl=None)
    assert type(adapter.chat_model) is OpenRouterChatOpenAI
    adapter.bind_tools([ping]).invoke(history())
    assert marks(seen[0]) == 0


def test_unbound_claude_call_is_unmarked(monkeypatch) -> None:
    adapter, seen = build(monkeypatch)
    adapter.invoke(history())
    assert marks(seen[0]) == 0


def test_call_argument_never_reaches_the_wire(monkeypatch) -> None:
    adapter, seen = build(monkeypatch)
    adapter.bind_tools([ping]).invoke(history())
    assert b"ziro_cache_ttl" not in seen[0].content


def test_payload_with_a_different_message_count_is_left_unmarked(monkeypatch) -> None:
    adapter, _ = build(monkeypatch)
    real = ChatOpenAI._get_request_payload

    def fewer(self, *args, **kw):
        payload = real(self, *args, **kw)
        return {**payload, "messages": payload["messages"][1:]}

    monkeypatch.setattr(ChatOpenAI, "_get_request_payload", fewer)
    payload = adapter.chat_model._get_request_payload(history(), ziro_cache_ttl="5m")
    assert "cache_control" not in json.dumps(payload)


@pytest.mark.parametrize("how", ["invoke", "stream"])
def test_rejected_marker_is_dropped_and_retried_once(monkeypatch, how) -> None:
    adapter, seen = build(monkeypatch, refuse="cache_control: Extra inputs are not permitted")
    for _ in range(2):  # a fresh bind copy, as the agent node makes
        bound = adapter.bind_tools([ping])
        assert bound.invoke(history()) if how == "invoke" else list(bound.stream(history()))
    assert [marks(r) for r in seen] == [2, 0, 0]


def test_session_header_still_sent(monkeypatch) -> None:
    adapter, seen = build(monkeypatch)
    adapter.bind_tools([ping]).invoke(history(), {"configurable": {"thread_id": "T"}})
    assert seen[0].headers["x-session-id"] and marks(seen[0]) == 2


# --- #209: tools the model may not call ---


def _native(monkeypatch: pytest.MonkeyPatch):
    from ziro.llm.providers.openai.adapter import OpenAIAdapter

    return OpenAIAdapter.build(model="gpt-x", connection=Connection(api_key="k", base_url="http://gw/v1", headers={}),
                               params=GenParams(), retry_cfg=RetryConfig(enabled=False))


def _kwargs(adapter) -> dict:
    return getattr(adapter.runnable, "kwargs")


def _payload(adapter) -> dict:
    return adapter.runnable.bound._get_request_payload([HumanMessage("h")], **_kwargs(adapter))


@pytest.mark.parametrize("which", ["openai", "openrouter"])
def test_openai_style_uncallable_payload(monkeypatch, which) -> None:
    adapter = _native(monkeypatch) if which == "openai" else build(monkeypatch)[0]
    callable_, not_callable = _payload(adapter.bind_tools([ping])), _payload(adapter.bind_tools_uncallable([ping]))
    assert not_callable["tools"] == callable_["tools"] and not_callable["tool_choice"] == "none"
    assert "tool_choice" not in callable_
    assert "tool_choice" not in _kwargs(adapter.bind_tools_uncallable([]))


@pytest.mark.parametrize("supported, sent", [(False, False), (None, True), (True, True)])
def test_tool_choice_support_decides(monkeypatch, supported, sent) -> None:
    adapter, _ = build(monkeypatch)
    monkeypatch.setattr(OpenrouterAdapter, "supports", lambda self, parameter: supported)
    kwargs = _kwargs(adapter.bind_tools_uncallable([ping]))
    assert ("tool_choice" in kwargs) is sent and bool(kwargs["tools"]) is sent


def test_uncallable_call_marks_only_the_system_block(monkeypatch) -> None:
    adapter, seen = build(monkeypatch)
    adapter.bind_tools_uncallable([ping]).invoke(history(), {"configurable": {"thread_id": "T"}})
    assert marks(seen[0]) == 1 and body(seen[0])["messages"][0]["content"][0]["cache_control"] == MARK
    assert body(seen[0])["tool_choice"] == "none"
    assert seen[0].headers["x-session-id"]  # the copy keeps the adapter's fields


def test_empty_bind_carries_no_marker(monkeypatch) -> None:
    adapter, seen = build(monkeypatch)
    adapter.bind_tools([]).invoke(history())
    assert marks(seen[0]) == 0


def test_uncallable_copy_keeps_adapter_fields(monkeypatch) -> None:
    for adapter in (_native(monkeypatch), build(monkeypatch)[0]):
        setattr(adapter, "_ziro_build", "b")
        copy = adapter.bind_tools_uncallable([ping])
        assert vars(copy).keys() == vars(adapter).keys()
        changed = {k for k in vars(copy) if vars(copy)[k] is not vars(adapter)[k]}
        assert changed <= {"_runnable", "_marks", "_uncallable"}
