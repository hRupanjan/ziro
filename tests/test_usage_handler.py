"""One event for each provider call that completed."""
import dataclasses
from unittest.mock import MagicMock

import openai
import pytest
from langchain_core.callbacks import BaseCallbackHandler, CallbackManager
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from loguru import logger

from tests.usage_gateway import gateway
from ziro.core.retry import RetryConfig
from ziro.llm import registry
from ziro.llm.registry import build_adapter
from ziro.llm.usage_handler import UsageHandler, reporting_copy
from ziro.usage import set_default_usage_listener


@pytest.mark.parametrize("provider", ["openai", "openrouter", "anthropic"])
@pytest.mark.parametrize("stream", [True, False])
def test_one_event_per_call(gateway, provider, stream):
    events = []
    adapter = build_adapter(provider, model="m", max_tokens=20, on_usage=events.append)
    for count, model in enumerate([adapter, adapter.bind_tools([])], 1):
        if stream:
            list(model.stream("SECRET"))
        else:
            model.invoke("SECRET")
        assert len(events) == count
        event = events[-1]
        assert (event.provider, event.model, event.input_tokens, event.output_tokens) == (provider, "m", 13, 2)
        assert event.cost_usd == (0.012 if provider == "openrouter" else None)
        assert (event.thread_id, event.root_thread, event.kind) == (None, None, "background")
        if provider == "anthropic":
            assert (event.cached_tokens, event.cache_write_tokens) == (3, 2)
        assert "SECRET" not in repr(event)


def test_retry_gives_one_event(gateway, monkeypatch):
    import httpx

    events = []
    original = gateway.respond
    attempts = []

    def respond(request):
        attempts.append(request)
        if len(attempts) == 1:
            return httpx.Response(500, headers={"x-should-retry": "false"}, json={"error": {"message": "retry"}})
        return original(request)

    monkeypatch.setattr(gateway, "respond", respond)
    model = build_adapter(None, model="m", retry_cfg=RetryConfig(exponential_jitter=False), on_usage=events.append)
    assert model.invoke("hi").content == "ok"
    assert len(attempts) == 2 and len(events) == 1
    gateway.refusals = ("model",)
    with pytest.raises(openai.BadRequestError):
        model.invoke("hi")
    assert len(events) == 1


@pytest.mark.parametrize("metadata", [None, {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}])
@pytest.mark.parametrize("cost", [True, "0.1", float("nan"), float("inf"), -1, 0, 0.1])
def test_missing_counts_and_cost(metadata, cost):
    events = []
    message = AIMessage("hi", usage_metadata=metadata, response_metadata={"ziro_cost": [0.2, cost]})
    UsageHandler("openrouter", "m", events.append, takes_cost=True).on_llm_end(
        LLMResult(generations=[[ChatGeneration(message=message)]]))
    event, = events
    assert (event.input_tokens, event.output_tokens, event.cached_tokens, event.cache_write_tokens) == (None,) * 4
    assert event.cost_usd == (cost if cost in (0, 0.1) else None)


def test_custom_provider_cost_ignored(gateway, monkeypatch):
    custom = dataclasses.replace(registry.get_provider("openrouter"), name="custom")
    monkeypatch.setitem(registry._PROVIDERS, "custom", custom)
    events = []
    reporting_copy(build_adapter("custom", model="m"), events.append).invoke("hi")
    assert events[0].cost_usd is None and events[0].provider == "custom"


def test_rebuilt_adapter_keeps_the_listener(gateway, monkeypatch):
    monkeypatch.setattr("ziro.llm.capabilities.mark_rejected", lambda *_: None)
    monkeypatch.setattr("ziro.llm.capabilities.get_max_completion_tokens", lambda *_: None)
    events = []
    model = build_adapter(None, model="m", max_tokens=10, reasoning_effort="high", on_usage=events.append)
    registry.raise_max_tokens_adapter(model).invoke("hi")
    registry.lower_effort_adapter(model).invoke("hi")
    assert len(events) == 2


def test_listener_error_stays_inside(gateway, caplog):
    def fail(_):
        raise ValueError("SECRET")

    log = []
    sink = logger.add(log.append)
    try:
        assert build_adapter(None, model="m", on_usage=fail).invoke("hi").content == "ok"
    finally:
        logger.remove(sink)
    assert "usage listener failed: ValueError" in "".join(log)
    assert "SECRET" not in "".join(log) + caplog.text


@pytest.mark.parametrize("manager", [True, False])
def test_copy_replaces_an_existing_handler(gateway, manager):
    default, a, b, host = [], [], [], []
    set_default_usage_listener(default.append)
    original = build_adapter(None, model="m", max_tokens=10)
    build = original._ziro_build

    class HostHandler(BaseCallbackHandler):
        def on_llm_end(self, response, **kwargs):
            host.append(response)

    handlers = [HostHandler(), *original.chat_model.callbacks]
    callbacks = CallbackManager(handlers) if manager else handlers
    original.chat_model.callbacks = callbacks
    first = reporting_copy(original, a.append)
    second = reporting_copy(original, b.append)
    assert first.chat_model.root_client is original.chat_model.root_client
    first.invoke("hi")
    second.invoke("hi")
    registry.raise_max_tokens_adapter(first).invoke("hi")
    assert not default
    original.invoke("hi")
    assert (len(default), len(a), len(b), len(host)) == (1, 2, 1, 3)
    assert original._ziro_build is build and original.chat_model.callbacks is callbacks


def test_unknown_adapter_warns_once():
    class Unknown:
        pass

    adapter = Unknown()
    log = []
    sink = logger.add(log.append)
    try:
        for _ in range(2):
            assert reporting_copy(adapter, list().append) is adapter
    finally:
        logger.remove(sink)
    assert "".join(log).count("Unknown cannot report token usage") == 1


def test_no_listener_skips_event_construction(gateway, monkeypatch):
    origin = MagicMock()
    monkeypatch.setattr("ziro.llm.usage_handler._origin", origin)
    assert build_adapter(None, model="m").invoke("hi").content == "ok"
    origin.assert_not_called()


async def test_refused_stream_options_only_report_the_finished_call(gateway):
    gateway.costs = ()
    gateway.refusals = ("include_usage",)
    events = []
    adapter = build_adapter("openai", model="m", on_usage=events.append)
    assert [chunk.content async for chunk in adapter.astream("hi")][0] == "ok"
    assert len(gateway.requests) == 2
    event, = events
    assert event.input_tokens is event.output_tokens is None
