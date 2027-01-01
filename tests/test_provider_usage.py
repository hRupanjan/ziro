"""Provider usage on the wire, including LangGraph's implicit streaming of invoke."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import httpx
import openai
import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import MessagesState, StateGraph

from ziro.llm.models import Connection, GenParams
from ziro.llm.providers.openai.adapter import OpenAIAdapter
from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter


@dataclass
class Gateway:
    refusals: tuple[str, ...] = ()
    costs: tuple[float | None, ...] = ()
    requests: list[dict] = field(default_factory=list)

    def build(
        self, provider: type[OpenAIAdapter] | type[OpenrouterAdapter], model: str = "m"
    ) -> OpenAIAdapter | OpenrouterAdapter:
        adapter = provider.build(
            model=model, connection=Connection(api_key="test", base_url="http://gw/v1"), params=GenParams()
        )
        transport = httpx.MockTransport(self.respond)
        adapter.chat_model.client._client._client = httpx.Client(transport=transport)
        adapter.chat_model.async_client._client._client = httpx.AsyncClient(transport=transport)
        return adapter

    def respond(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        for key in self.refusals:
            if key in body or key in body.get("stream_options", {}):
                return httpx.Response(
                    422 if key == "include_usage" else 400, json={"error": {"message": f"Unsupported parameter: {key}"}}
                )

        base = {"id": "x", "created": 0, "model": body["model"]}
        message = {"role": "assistant", "content": "ok"}
        usage = {"prompt_tokens": 13, "completion_tokens": 2, "total_tokens": 15}
        if not body.get("stream"):
            return httpx.Response(200, json={
                **base, "object": "chat.completion",
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                "usage": {**usage, "cost": self.costs[-1]} if self.costs else usage,
            })

        chunks: list[dict] = [{"choices": [{"index": 0, "delta": message, "finish_reason": "stop"}]}]
        if self.costs:
            for cost in self.costs:
                chunks.append({"choices": [], "usage": {**usage, "cost": cost} if cost is not None else usage})
        elif body.get("stream_options", {}).get("include_usage"):
            chunks.append({"choices": [], "usage": usage})
        payload = "".join(
            f"data: {json.dumps(dict(base, object='chat.completion.chunk', **chunk))}\n\n"
            for chunk in chunks
        )
        return httpx.Response(200, text=payload + "data: [DONE]\n\n", headers={"content-type": "text/event-stream"})


def test_custom_endpoint_stream_counts() -> None:
    gateway = Gateway()
    chunks = list(gateway.build(OpenAIAdapter).stream("hi"))
    assert gateway.requests[0]["stream_options"] == {"include_usage": True}
    counts = [c.usage_metadata for c in chunks if isinstance(c, AIMessageChunk) and c.usage_metadata]
    assert [(u["input_tokens"], u["output_tokens"]) for u in counts] == [(13, 2)]


@pytest.mark.parametrize("refusals", [
    ("stream_options",), ("include_usage",),
    ("prompt_cache_key", "stream_options"), ("include_usage", "prompt_cache_key"),
])
@pytest.mark.parametrize("use_async", [False, True])
async def test_refused_options_dropped_once_across_bindings(refusals: tuple[str, ...], use_async: bool) -> None:
    gateway = Gateway(refusals)
    adapter = gateway.build(OpenAIAdapter)
    bound = adapter.bind_tools([])
    if use_async:
        assert [c.content async for c in bound.astream("hi")][0] == "ok"
    else:
        assert list(bound.stream("hi"))[0].content == "ok"
    assert list(adapter.stream("hi"))[0].content == "ok"
    assert adapter.bind_tools([]).invoke("hi").content == "ok"

    expected = {"stream_options", "prompt_cache_key"}
    assert len(gateway.requests) == len(refusals) + 3
    for i, body in enumerate(gateway.requests):
        assert body.keys() & {"stream_options", "prompt_cache_key"} == expected
        if i < len(refusals):
            expected.remove("stream_options" if refusals[i] == "include_usage" else refusals[i])


async def test_unrelated_bad_request_propagates() -> None:
    gateway = Gateway(("model",))
    with pytest.raises(openai.BadRequestError):
        async for _ in gateway.build(OpenAIAdapter).astream("hi"):
            pytest.fail("unexpected chunk")
    assert len(gateway.requests) == 1


@pytest.mark.parametrize("use_async", [False, True])
async def test_no_retry_after_first_chunk(monkeypatch: pytest.MonkeyPatch, use_async: bool) -> None:
    gateway = Gateway()
    adapter = gateway.build(OpenAIAdapter)
    chat = type(adapter.chat_model)
    convert = chat._convert_chunk_to_generation_chunk

    def fail_on_usage(self, chunk, *args, **kwargs):
        if chunk.get("usage"):
            response = httpx.Response(400, request=httpx.Request("POST", "http://gw/v1"))
            raise openai.BadRequestError("stream_options", response=response, body=None)
        return convert(self, chunk, *args, **kwargs)

    monkeypatch.setattr(chat, "_convert_chunk_to_generation_chunk", fail_on_usage)
    with pytest.raises(openai.BadRequestError):
        if use_async:
            async for _ in adapter.astream("hi"):
                pass
        else:
            list(adapter.stream("hi"))
    assert len(gateway.requests) == 1


@pytest.mark.parametrize("model", ["openai/x", "anthropic/claude-haiku-4.5"])
def test_openrouter_cost_stream_and_plain(model: str) -> None:
    adapter = Gateway(costs=(0.012,)).build(OpenrouterAdapter, model)
    chunks = list(adapter.stream("hi"))
    assert [c.response_metadata["ziro_cost"] for c in chunks if "ziro_cost" in c.response_metadata] == [[0.012]]
    assert adapter.invoke("hi").response_metadata["token_usage"]["cost"] == 0.012


def test_openrouter_no_cost() -> None:
    adapter = Gateway(costs=(None,)).build(OpenrouterAdapter)
    assert all("ziro_cost" not in chunk.response_metadata for chunk in adapter.stream("hi"))


@pytest.mark.parametrize("provider,refusals", [
    (OpenAIAdapter, ()), (OpenAIAdapter, ("stream_options",)), (OpenrouterAdapter, ()),
])
@pytest.mark.parametrize("use_async", [False, True])
async def test_graph_streams_invoke(
    provider: type[OpenAIAdapter] | type[OpenrouterAdapter], refusals: tuple[str, ...], use_async: bool
) -> None:
    router = provider is OpenrouterAdapter
    gateway = Gateway(refusals, costs=(0.0, 0.012) if router else ())
    adapter = gateway.build(provider).bind_tools([])

    def sync_node(state: MessagesState, config: RunnableConfig) -> dict:
        return {"messages": [adapter.invoke(state["messages"], config)]}

    async def async_node(state: MessagesState, config: RunnableConfig) -> dict:
        return {"messages": [await adapter.ainvoke(state["messages"], config)]}

    builder = StateGraph(MessagesState)
    builder.add_node("chat", async_node if use_async else sync_node)
    builder.set_entry_point("chat")
    graph = builder.compile()
    initial: MessagesState = {"messages": [HumanMessage("hi")]}
    if use_async:
        events = [event async for event in graph.astream(initial, stream_mode=["messages", "values"])]
    else:
        events = list(graph.stream(initial, stream_mode=["messages", "values"]))
    final = [data for mode, data in events if mode == "values"][-1]
    assert isinstance(final, dict)
    reply = final["messages"][-1]
    assert isinstance(reply, AIMessage) and reply.content == "ok"
    assert all(req["stream"] for req in gateway.requests)
    if router:
        assert reply.response_metadata["ziro_cost"] == [0.0, 0.012]
    elif refusals:
        assert ["stream_options" in req for req in gateway.requests] == [True, False]
        assert reply.usage_metadata is None
    else:
        assert reply.usage_metadata and reply.usage_metadata["input_tokens"] == 13
