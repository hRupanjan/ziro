"""OpenrouterAdapter: the LLMAdapter backed by OpenRouter via langchain-openai's
ChatOpenAI."""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator, Iterator

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, BaseMessageChunk
from langchain_core.runnables import Runnable, RunnableConfig
from langchain_core.tools import BaseTool
from langchain_openai.chat_models import ChatOpenAI
from loguru import logger
from pydantic import SecretStr

from ziro.core.retry import RetryConfig, apply_retry
from ziro.llm import cache
from ziro.llm.adapter import (
    LLMAdapter,
    cache_routing_key,
    dedupe_stream_metadata,
    session_headers,
    split_session_headers,
)
from ziro.llm.cache import CacheTtl
from ziro.llm.models import Connection, GatedSource, GenParams


def provider_routing() -> dict | None:
    """OpenRouter's ``provider`` request field, from ``OPENROUTER_PROVIDER`` (a JSON object,
    e.g. ``{"ignore": ["Cohere"]}``), sent as is. Unset or blank: OpenRouter routes freely.
    A model served by many hosts behaves differently per host, so an eval pins or excludes some."""
    raw = os.getenv("OPENROUTER_PROVIDER", "").strip()
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"OPENROUTER_PROVIDER is not valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("OPENROUTER_PROVIDER must be a JSON object, e.g. {\"ignore\": [\"Cohere\"]}")
    return value


class OpenrouterAdapter(LLMAdapter):
    """Wraps a ``ChatOpenAI`` pointed at OpenRouter, with retry applied once at
    construction (and re-applied on ``bind_tools``)."""

    client_attr = "_chat_model"
    provider_name = "openrouter"

    @classmethod
    def supported_efforts(cls, model: str) -> frozenset[str]:
        return frozenset({"off", "low", "medium", "high", "xhigh"})

    def __init__(
        self,
        chat_model: ChatOpenAI,
        retry_cfg: RetryConfig | None = None,
        header_templates: dict[str, str] | None = None,
        session_id_header: bool = False,
        cache_ttl: CacheTtl | None = None,
    ):
        self._chat_model = chat_model
        self._retry_cfg = retry_cfg or RetryConfig()
        self._runnable: Runnable = apply_retry(chat_model, self._retry_cfg)
        # Per-request headers filled from the call's thread id (see split_session_headers),
        # plus F54's x-session-id cache routing hint.
        self._header_templates = dict(header_templates or {})
        self._session_id_header = session_id_header
        # #208: set for a Claude model with caching on. Only a tool-bound copy marks: the agent node alone
        # repeats a prefix. The state is a dict so bind copies share the drop.
        self._cache_ttl = cache_ttl
        self._marks = False
        self._uncallable = False
        self._cache_state = {"rejected": False}
        self._fallback_session = uuid.uuid4().hex

    def _call_kwargs(self, config: RunnableConfig | None) -> dict:
        headers = session_headers(self._header_templates, config, self._fallback_session)
        if self._session_id_header:
            headers["x-session-id"] = cache_routing_key(config, self._fallback_session)
        kwargs: dict = {"extra_headers": headers} if headers else {}
        if self._cache_ttl is not None and self._marks and not self._cache_state["rejected"]:
            # read and removed by CachingChatOpenAI
            kwargs["ziro_cache_ttl"] = self._cache_ttl
            kwargs["ziro_cache_system_only"] = self._uncallable
        return kwargs

    def _drop_marker(self, exc: BaseException, kwargs: dict) -> bool:
        """Stop marking after a refusal of the marker; ``True`` to retry once."""
        if "ziro_cache_ttl" not in kwargs or not cache.rejects_marker(exc):
            return False
        del kwargs["ziro_cache_ttl"], kwargs["ziro_cache_system_only"]
        if not self._cache_state["rejected"]:
            self._cache_state["rejected"] = True
            logger.warning("{}: OpenRouter rejected cache_control; sending requests without it", self.model)
        return True

    @classmethod
    def build(
        cls,
        *,
        model: str,
        connection: Connection,
        params: GenParams,
        retry_cfg: RetryConfig | None = None,
        gate: GatedSource | None = None,
    ) -> "OpenrouterAdapter":
        """Construct the underlying ``ChatOpenAI`` with OpenRouter-catalog-gated
        kwargs, then wrap it. ``max_tokens``/``reasoning`` are sent only when the
        model's OpenRouter catalog entry advertises support (or the catalog is
        unavailable, in which case we stay permissive).

        Resolve the public ``ChatOpenAI`` and ``supports_parameter`` on every build
        so tests can replace them at their source.
        """
        import langchain_openai

        from ziro.llm.adapter import routing_hints_enabled
        from ziro.llm.providers.openrouter.catalog import supports_parameter

        kwargs: dict = {}
        if params.max_tokens and supports_parameter(model, "max_tokens") is not False:
            kwargs["max_completion_tokens"] = params.max_tokens
        effort = (params.reasoning_effort or "").strip().lower()
        if effort == "off":
            effort = ""
        if effort and supports_parameter(model, "reasoning") is not False:
            kwargs["extra_body"] = {"reasoning": {"effort": effort}}
        if routing := provider_routing():
            kwargs.setdefault("extra_body", {})["provider"] = routing
        if params.temperature is not None:
            kwargs["temperature"] = params.temperature

        ttl = cache.cache_ttl() if cache.is_claude(model) else None
        chat_cls = langchain_openai.ChatOpenAI
        if chat_cls is ChatOpenAI:
            from ziro.llm.providers.openrouter.caching_chat import CachingChatOpenAI, OpenRouterChatOpenAI

            chat_cls = CachingChatOpenAI if ttl is not None else OpenRouterChatOpenAI

        headers = connection.headers or {}
        static, templates = split_session_headers(headers)
        chat_model = chat_cls(
            model=model,
            api_key=SecretStr(connection.api_key),
            base_url=connection.base_url,
            default_headers=static,
            **kwargs,
        )
        # A user-configured x-session-id (static or template) wins over the routing hint.
        session_id_header = routing_hints_enabled() and not any(
            k.lower() == "x-session-id" for k in headers
        )
        return cls(chat_model, retry_cfg, templates, session_id_header, ttl)

    @property
    def model(self) -> str:
        return self._chat_model.model_name

    @property
    def chat_model(self) -> ChatOpenAI:
        """Escape hatch to the raw, un-retried ``ChatOpenAI`` — for introspection
        and tests. Application code should use ``invoke``/``stream``."""
        return self._chat_model

    @property
    def runnable(self) -> Runnable:
        """The retry-wrapped Runnable actually used for invoke/stream."""
        return self._runnable

    def invoke(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> BaseMessage:
        kwargs = self._call_kwargs(config)
        try:
            reply = self._runnable.invoke(messages, config, **kwargs)
        except Exception as exc:
            if not self._drop_marker(exc, kwargs):
                raise
            reply = self._runnable.invoke(messages, config, **kwargs)
        return dedupe_stream_metadata(reply)

    async def ainvoke(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> BaseMessage:
        kwargs = self._call_kwargs(config)
        try:
            reply = await self._runnable.ainvoke(messages, config, **kwargs)
        except Exception as exc:
            if not self._drop_marker(exc, kwargs):
                raise
            reply = await self._runnable.ainvoke(messages, config, **kwargs)
        return dedupe_stream_metadata(reply)

    def stream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> Iterator[BaseMessageChunk]:
        kwargs = self._call_kwargs(config)
        started = False
        try:
            for chunk in self._runnable.stream(messages, config, **kwargs):
                started = True
                yield chunk
        except Exception as exc:
            if started or not self._drop_marker(exc, kwargs):
                raise
            yield from self._runnable.stream(messages, config, **kwargs)

    async def astream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> AsyncIterator[BaseMessageChunk]:
        kwargs = self._call_kwargs(config)
        started = False
        try:
            async for chunk in self._runnable.astream(messages, config, **kwargs):
                started = True
                yield chunk
        except Exception as exc:
            if started or not self._drop_marker(exc, kwargs):
                raise
            async for chunk in self._runnable.astream(messages, config, **kwargs):
                yield chunk

    def bind_tools(self, tools: list[BaseTool]) -> "OpenrouterAdapter":
        return self._bound(tools)

    def bind_tools_uncallable(self, tools: list[BaseTool]) -> "OpenrouterAdapter":
        if not tools or self.supports("tool_choice") is False:
            return self.bind_tools([])
        new = self._bound(tools, tool_choice="none")
        new._uncallable = True
        return new

    def _bound(self, tools: list[BaseTool], tool_choice: str | None = None) -> "OpenrouterAdapter":
        bound = self._chat_model.bind_tools(tools, tool_choice=tool_choice)
        new = OpenrouterAdapter.__new__(OpenrouterAdapter)
        new._chat_model = self._chat_model
        new._retry_cfg = self._retry_cfg
        new._runnable = apply_retry(bound, self._retry_cfg)
        new._header_templates = self._header_templates
        new._session_id_header = self._session_id_header
        new._cache_ttl = self._cache_ttl
        new._cache_state = self._cache_state
        new._marks = bool(tools)  # without tools the prefix differs from every other call
        new._uncallable = False
        new._fallback_session = self._fallback_session
        if hasattr(self, "_ziro_build"):
            setattr(new, "_ziro_build", getattr(self, "_ziro_build"))
        return new

    def context_window(self) -> int | None:
        from ziro.llm.providers.openrouter.catalog import get_context_length

        return get_context_length(self.model)

    def max_output_tokens(self) -> int | None:
        from ziro.llm.providers.openrouter.catalog import get_max_completion_tokens

        return get_max_completion_tokens(self.model)

    def supports(self, parameter: str) -> bool | None:
        from ziro.llm.providers.openrouter.catalog import supports_parameter

        return supports_parameter(self.model, parameter)
