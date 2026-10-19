"""OpenAIAdapter: the LLMAdapter backed by native OpenAI via langchain-openai's
ChatOpenAI. Mirrors OpenrouterAdapter's shared body (retry applied once at
construction / re-applied on bind_tools) verbatim; only ``build()`` differs
(no OpenRouter base_url default, gated via this package's own catalog)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, BaseMessageChunk
from langchain_core.runnables import Runnable, RunnableConfig
from langchain_core.tools import BaseTool
from pydantic import SecretStr

from ziro.core.retry import RetryConfig, apply_retry
from ziro.llm.adapter import LLMAdapter, session_headers, split_session_headers
from ziro.llm.models import Connection, GenParams


class OpenAIAdapter(LLMAdapter):
    """Wraps a ``ChatOpenAI`` pointed at native OpenAI (or an OpenAI-compatible
    ``base_url``), with retry applied once at construction (and re-applied on
    ``bind_tools``)."""

    @classmethod
    def supported_efforts(cls, model: str) -> frozenset[str]:
        return frozenset({"off", "low", "medium", "high"})

    def __init__(
        self,
        chat_model,
        retry_cfg: RetryConfig | None = None,
        header_templates: dict[str, str] | None = None,
    ):
        self._chat_model = chat_model
        self._retry_cfg = retry_cfg or RetryConfig()
        self._runnable: Runnable = apply_retry(chat_model, self._retry_cfg)
        # Per-request headers filled from the call's thread id (custom gateways
        # such as OpenCode route by session); see split_session_headers.
        self._header_templates = dict(header_templates or {})
        self._fallback_session = uuid.uuid4().hex

    def _call_kwargs(self, config: RunnableConfig | None) -> dict:
        if not self._header_templates:
            return {}
        return {"extra_headers": session_headers(self._header_templates, config, self._fallback_session)}

    @classmethod
    def build(
        cls,
        *,
        model: str,
        connection: Connection,
        params: GenParams,
        retry_cfg: RetryConfig | None = None,
    ) -> "OpenAIAdapter":
        """Construct the underlying ``ChatOpenAI`` with this package's
        catalog-gated kwargs, then wrap it. ``ChatOpenAI`` is imported here (not
        at module top) so the SDK loads only when a turn actually builds an
        adapter — reads of the registry / catalog stay torch-free."""
        from langchain_openai import ChatOpenAI

        from ziro.llm.providers.openai import catalog

        kwargs: dict = {}
        if params.max_tokens and catalog.supports_parameter(model, "max_completion_tokens"):
            kwargs["max_completion_tokens"] = params.max_tokens
        if params.temperature is not None and catalog.supports_parameter(model, "temperature"):
            kwargs["temperature"] = params.temperature
        effort = (params.reasoning_effort or "").strip().lower()
        if effort and effort != "off" and catalog.supports_parameter(model, "reasoning"):
            kwargs["reasoning_effort"] = effort

        static, templates = split_session_headers(connection.headers or {})
        chat_model = ChatOpenAI(
            model=model,
            api_key=SecretStr(connection.api_key),
            base_url=connection.base_url,
            default_headers=static,
            **kwargs,
        )
        return cls(chat_model, retry_cfg, templates)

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
        return self._runnable.invoke(messages, config, **self._call_kwargs(config))

    async def ainvoke(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> BaseMessage:
        return await self._runnable.ainvoke(messages, config, **self._call_kwargs(config))

    def stream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> Iterator[BaseMessageChunk]:
        yield from self._runnable.stream(messages, config, **self._call_kwargs(config))

    async def astream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> AsyncIterator[BaseMessageChunk]:
        async for chunk in self._runnable.astream(messages, config, **self._call_kwargs(config)):
            yield chunk

    def bind_tools(self, tools: list[BaseTool]) -> "OpenAIAdapter":
        bound = self._chat_model.bind_tools(tools)
        new = OpenAIAdapter.__new__(OpenAIAdapter)
        new._chat_model = self._chat_model
        new._retry_cfg = self._retry_cfg
        new._runnable = apply_retry(bound, self._retry_cfg)
        new._header_templates = self._header_templates
        new._fallback_session = self._fallback_session
        if hasattr(self, "_ziro_build"):
            setattr(new, "_ziro_build", getattr(self, "_ziro_build"))
        return new

    def context_window(self) -> int | None:
        from ziro.llm.providers.openai.catalog import get_context_length

        return get_context_length(self.model)

    def max_output_tokens(self) -> int | None:
        from ziro.llm.providers.openai.catalog import get_max_completion_tokens

        return get_max_completion_tokens(self.model)

    def supports(self, parameter: str) -> bool | None:
        from ziro.llm.providers.openai.catalog import supports_parameter

        return supports_parameter(self.model, parameter)
