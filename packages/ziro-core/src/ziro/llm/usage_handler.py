"""Report finished calls on the underlying model, including implicit streams."""
from __future__ import annotations

import asyncio
import copy
import math
import time
from dataclasses import replace
from typing import TypeVar

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.callbacks.base import BaseCallbackManager
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langgraph.config import get_config
from loguru import logger

from ziro.core.retry import apply_retry
from ziro.llm.adapter import LLMAdapter
from ziro.llm.cache import cache_usage
from ziro.llm.registry import AdapterBuild
from ziro.usage import UsageEvent, UsageKind, UsageListener, _background_thread, default_usage_listener


def _origin() -> tuple[str | None, UsageKind]:
    try:
        thread = _background_thread.get()
        chat = False
    except LookupError:
        try:
            config = get_config()
        except RuntimeError:
            return None, "background"
        # Metadata can retain the parent's id in a nested graph.
        thread = config.get("configurable", {}).get("thread_id")
        chat = config.get("metadata", {}).get("langgraph_node") == "agent"
    if thread and "::sub::" in thread:
        return thread, "subagent"
    if chat and not (thread or "").startswith("job::"):
        return thread, "chat"
    return thread, "background"


def running_thread_id() -> str | None:
    return _origin()[0]


def _cost(metadata: dict) -> float | None:
    streamed = metadata.get("ziro_cost")
    usage = metadata.get("token_usage")
    if isinstance(streamed, list) and streamed:
        cost = streamed[-1]
    elif isinstance(usage, dict):
        cost = usage.get("cost")
    else:
        return None
    if isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0:
        return float(cost)
    return None


class UsageHandler(BaseCallbackHandler):
    ignore_chat_model = True

    def __init__(self, provider: str, model: str, listener: UsageListener | None, *, takes_cost: bool) -> None:
        self.provider = provider
        self.model = model
        self.listener = listener
        self.takes_cost = takes_cost

    def on_llm_end(self, response: LLMResult, **kwargs: object) -> None:
        try:
            listener = self.listener if self.listener is not None else default_usage_listener()
            if listener is None:
                return
            generation = response.generations[0][0]
            if not isinstance(generation, ChatGeneration) or not isinstance(generation.message, AIMessage):
                return
            message = generation.message
            usage = message.usage_metadata
            inputs = outputs = cached = written = None
            if usage and (usage["input_tokens"] or usage["output_tokens"]):
                inputs, outputs = usage["input_tokens"], usage["output_tokens"]
                if usage.get("input_token_details") is not None:
                    cached, written = cache_usage(message)
            thread, kind = _origin()
            listener(UsageEvent(
                time.time(), thread, thread.partition("::sub::")[0] if thread else None, kind,
                self.provider, self.model, inputs, cached, written, outputs,
                _cost(message.response_metadata) if self.takes_cost else None,
            ))
        except (Exception, asyncio.CancelledError) as exc:
            # LangChain would log the exception text, which can include host data.
            logger.warning("usage listener failed: {}", type(exc).__name__)


def attach_usage(model: BaseChatModel, handler: UsageHandler) -> None:
    callbacks = getattr(model, "callbacks", None)
    if isinstance(callbacks, BaseCallbackManager):
        manager = callbacks.copy()
        for old in callbacks.handlers:
            if isinstance(old, UsageHandler):
                manager.remove_handler(old)
        manager.add_handler(handler, inherit=False)
        model.callbacks = manager
    else:
        model.callbacks = [cb for cb in callbacks or [] if not isinstance(cb, UsageHandler)] + [handler]


_Model = TypeVar("_Model", BaseChatModel, LLMAdapter)
_warned: set[type] = set()


def reporting_copy(adapter: _Model, listener: UsageListener | None) -> _Model:
    """Share the host's connection but keep its callbacks and rebuild settings private."""
    if not isinstance(adapter, LLMAdapter) or not adapter.client_attr:
        cls = type(adapter)
        if cls not in _warned and (listener is not None or default_usage_listener() is not None):
            _warned.add(cls)
            logger.warning("{} cannot report token usage", cls.__name__)
        return adapter
    result = copy.copy(adapter)
    build = getattr(adapter, "_ziro_build", None)
    provider = adapter.provider_name
    if isinstance(build, AdapterBuild):
        provider = build.provider or provider
        setattr(result, "_ziro_build", replace(build, on_usage=listener))
    model: BaseChatModel = getattr(adapter, adapter.client_attr).model_copy()
    attach_usage(model, UsageHandler(provider, adapter.model, listener, takes_cost=provider == "openrouter"))
    setattr(result, adapter.client_attr, model)
    result._runnable = apply_retry(model, adapter._retry_cfg)
    return result
