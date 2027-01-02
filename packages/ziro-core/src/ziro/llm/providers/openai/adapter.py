"""OpenAIAdapter: the LLMAdapter backed by native OpenAI via langchain-openai's
ChatOpenAI. Mirrors OpenrouterAdapter's shared body (retry applied once at
construction / re-applied on bind_tools) verbatim; only ``build()`` differs
(no OpenRouter base_url default, gated via this package's own catalog)."""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator, Iterator

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, BaseMessageChunk
from langchain_core.runnables import Runnable, RunnableConfig
from langchain_core.tools import BaseTool
from loguru import logger
from pydantic import SecretStr

from ziro.core.retry import RetryConfig, apply_retry
from ziro.llm.adapter import (
    LLMAdapter,
    cache_routing_key,
    session_headers,
    split_session_headers,
)
from ziro.llm.models import Connection, GatedSource, GenParams


# The refusal wording must sit next to the key: "Unrecognized request argument supplied: prompt_cache_key",
# 'Unknown name "prompt_cache_key": Cannot find field', "property 'prompt_cache_key' is unsupported", ...
_REFUSAL = (r"\b(?:unknown|unrecogni[sz]ed|unsupported|unexpected|not (?:supported|permitted|allowed|recogni[sz]ed)"
            r"|extra[ _](?:inputs?|fields?|forbidden)|cannot find field)\b")
_UNKNOWN_PARAM = re.compile(rf"{_REFUSAL}.{{0,60}}?prompt_cache_key|prompt_cache_key.{{0,60}}?{_REFUSAL}",
                            re.IGNORECASE | re.DOTALL)


def _rejects_cache_key(exc: BaseException) -> bool:
    """A gateway's 400/422 refusing ``prompt_cache_key`` as an unknown parameter (F54 Decision 19).

    Any other 400 that merely names it (an echoed request body, a bad value) keeps the key."""
    return getattr(exc, "status_code", None) in (400, 422) and _UNKNOWN_PARAM.search(str(exc)) is not None


class OpenAIAdapter(LLMAdapter):
    """Wraps a ``ChatOpenAI`` pointed at native OpenAI (or an OpenAI-compatible
    ``base_url``), with retry applied once at construction (and re-applied on
    ``bind_tools``)."""

    client_attr = "_chat_model"
    provider_name = "openai"

    @classmethod
    def supported_efforts(cls, model: str) -> frozenset[str]:
        return frozenset({"off", "low", "medium", "high"})

    def __init__(
        self,
        chat_model,
        retry_cfg: RetryConfig | None = None,
        header_templates: dict[str, str] | None = None,
        routing_hints: bool = False,
        gate: GatedSource | None = None,
    ):
        self._chat_model = chat_model
        self._retry_cfg = retry_cfg or RetryConfig()
        self._runnable: Runnable = apply_retry(chat_model, self._retry_cfg)
        # Per-request headers filled from the call's thread id (custom gateways
        # such as OpenCode route by session); see split_session_headers.
        self._header_templates = dict(header_templates or {})
        self._fallback_session = uuid.uuid4().hex
        # F54: prompt_cache_key per call; a dict so bind_tools copies share the drop.
        self._routing_hints = routing_hints
        self._cache_key_state = {"rejected": False}
        self._gate = gate

    def _call_options(self, config: RunnableConfig | None) -> tuple[dict, bool]:
        kwargs: dict = {}
        if self._header_templates:
            kwargs["extra_headers"] = session_headers(
                self._header_templates, config, self._fallback_session
            )
        if self._routing_hints and not self._cache_key_state["rejected"]:
            kwargs["prompt_cache_key"] = cache_routing_key(config, self._fallback_session)
        # Another in-flight call can disable usage while this request waits.
        return kwargs, bool(getattr(self._chat_model, "stream_usage", False))

    def _retry_after_error(self, exc: BaseException, kwargs: dict, stream_usage: bool) -> bool:
        """Explain a stopped Ollama server, or retry without a rejected request option."""
        from ziro.llm.catalog_models import CatalogCapabilities

        if isinstance(self._gate, CatalogCapabilities) and self._gate.ollama_address:
            from openai import APIConnectionError, APITimeoutError

            from ziro.llm.providers.openai.local_ollama import OllamaRefused

            if isinstance(exc, (OllamaRefused, APIConnectionError)) and not isinstance(exc, APITimeoutError):
                from ziro.llm.not_connected import NotConnected

                raise NotConnected(f"Ollama does not answer at {self._gate.ollama_address}. "
                                   "Start Ollama, then send the message again.") from exc

        if "prompt_cache_key" in kwargs and _rejects_cache_key(exc):
            if not self._cache_key_state["rejected"]:
                self._cache_key_state["rejected"] = True
                logger.warning("{}: gateway rejected prompt_cache_key; sending requests without it", self.model)
            return True
        if stream_usage and getattr(exc, "status_code", None) in (400, 422):
            message = str(exc).lower()
            if "stream_options" in message or "include_usage" in message:
                # Tool bindings share the model. A per-call stream_usage kwarg leaks into plain invoke.
                if self._chat_model.stream_usage:
                    self._chat_model.stream_usage = False
                    logger.warning("{}: gateway rejected stream_options; sending requests without it", self.model)
                return True
        return False

    @classmethod
    def build(
        cls,
        *,
        model: str,
        connection: Connection,
        params: GenParams,
        retry_cfg: RetryConfig | None = None,
        gate: GatedSource | None = None,
    ) -> "OpenAIAdapter":
        """Construct the underlying ``ChatOpenAI`` with this package's
        catalog-gated kwargs, then wrap it. ``ChatOpenAI`` is imported here (not
        at module top) so the SDK loads only when a turn actually builds an
        adapter — reads of the registry / catalog stay torch-free."""
        from langchain_openai import ChatOpenAI

        from ziro.llm.adapter import routing_hints_enabled
        from ziro.llm.catalog_models import CatalogCapabilities
        from ziro.llm.providers.openai import catalog

        kwargs: dict = {}
        limits = gate or catalog
        if params.max_tokens and limits.supports_parameter(model, "max_completion_tokens"):
            kwargs["max_completion_tokens"] = params.max_tokens
        if params.temperature is not None and limits.supports_parameter(model, "temperature"):
            kwargs["temperature"] = params.temperature
        effort = (params.reasoning_effort or "").strip().lower()
        if gate is not None and effort in ("off", "none"):
            effort = "none" if gate.thinks_by_default(model) else ""
        if effort and effort != "off" and limits.supports_parameter(model, "reasoning"):
            kwargs["reasoning_effort"] = effort

        if isinstance(gate, CatalogCapabilities) and gate.ollama_address:
            from ziro.llm.providers.openai.local_ollama import (
                AsyncOllamaClient,
                OllamaClient,
                is_loopback,
            )

            if is_loopback(gate.ollama_address):
                kwargs.update(http_client=OllamaClient(), http_async_client=AsyncOllamaClient())

        static, templates = split_session_headers(connection.headers or {})
        chat_model = ChatOpenAI(
            model=model,
            api_key=SecretStr(connection.api_key),
            base_url=connection.base_url,
            default_headers=static,
            stream_usage=True,
            **kwargs,
        )
        return cls(chat_model, retry_cfg, templates, routing_hints=routing_hints_enabled(), gate=gate)

    @property
    def model(self) -> str:
        return self._chat_model.model_name

    @property
    def chat_model(self):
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
        while True:
            kwargs, stream_usage = self._call_options(config)
            try:
                return self._runnable.invoke(messages, config, **kwargs)
            except Exception as exc:
                if not self._retry_after_error(exc, kwargs, stream_usage):
                    raise

    async def ainvoke(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> BaseMessage:
        while True:
            kwargs, stream_usage = self._call_options(config)
            try:
                return await self._runnable.ainvoke(messages, config, **kwargs)
            except Exception as exc:
                if not self._retry_after_error(exc, kwargs, stream_usage):
                    raise

    def stream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> Iterator[BaseMessageChunk]:
        started = False
        while True:
            kwargs, stream_usage = self._call_options(config)
            try:
                for chunk in self._runnable.stream(messages, config, **kwargs):
                    started = True
                    yield chunk
                return
            except Exception as exc:
                if started or not self._retry_after_error(exc, kwargs, stream_usage):
                    raise

    async def astream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> AsyncIterator[BaseMessageChunk]:
        started = False
        while True:
            kwargs, stream_usage = self._call_options(config)
            try:
                async for chunk in self._runnable.astream(messages, config, **kwargs):
                    started = True
                    yield chunk
                return
            except Exception as exc:
                if started or not self._retry_after_error(exc, kwargs, stream_usage):
                    raise

    def bind_tools(self, tools: list[BaseTool]) -> "OpenAIAdapter":
        return self._bound(tools)

    def bind_tools_uncallable(self, tools: list[BaseTool]) -> "OpenAIAdapter":
        if not tools or self.supports("tool_choice") is False:
            return self.bind_tools([])
        return self._bound(tools, tool_choice="none")

    def _bound(self, tools: list[BaseTool], **bind_kwargs: str) -> "OpenAIAdapter":
        bound = self._chat_model.bind_tools(tools, **bind_kwargs)
        new = OpenAIAdapter.__new__(OpenAIAdapter)
        new._chat_model = self._chat_model
        new._retry_cfg = self._retry_cfg
        new._runnable = apply_retry(bound, self._retry_cfg)
        new._header_templates = self._header_templates
        new._fallback_session = self._fallback_session
        new._routing_hints = self._routing_hints
        new._cache_key_state = self._cache_key_state
        new._gate = self._gate
        if hasattr(self, "_ziro_build"):
            setattr(new, "_ziro_build", getattr(self, "_ziro_build"))
        return new

    def context_window(self) -> int | None:
        from ziro.llm.providers.openai.catalog import get_context_length

        return self._gate.context_length(self.model) if self._gate else get_context_length(self.model)

    def max_output_tokens(self) -> int | None:
        from ziro.llm.providers.openai.catalog import get_max_completion_tokens

        return self._gate.max_completion_tokens(self.model) if self._gate else get_max_completion_tokens(self.model)

    def supports(self, parameter: str) -> bool | None:
        from ziro.llm.providers.openai.catalog import supports_parameter

        return (self._gate.supports_parameter if self._gate else supports_parameter)(self.model, parameter)
