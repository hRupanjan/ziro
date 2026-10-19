"""OpenrouterAdapter: the LLMAdapter backed by OpenRouter via langchain-openai's
ChatOpenAI."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, BaseMessageChunk
from langchain_core.runnables import Runnable, RunnableConfig
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from ziro.core.retry import RetryConfig, apply_retry
from ziro.llm.adapter import LLMAdapter, dedupe_stream_metadata
from ziro.llm.models import Connection, GenParams


class OpenrouterAdapter(LLMAdapter):
    """Wraps a ``ChatOpenAI`` pointed at OpenRouter, with retry applied once at
    construction (and re-applied on ``bind_tools``)."""

    @classmethod
    def supported_efforts(cls, model: str) -> frozenset[str]:
        return frozenset({"off", "low", "medium", "high", "xhigh"})

    def __init__(self, chat_model: ChatOpenAI, retry_cfg: RetryConfig | None = None):
        self._chat_model = chat_model
        self._retry_cfg = retry_cfg or RetryConfig()
        self._runnable: Runnable = apply_retry(chat_model, self._retry_cfg)

    @classmethod
    def build(
        cls,
        *,
        model: str,
        connection: Connection,
        params: GenParams,
        retry_cfg: RetryConfig | None = None,
    ) -> "OpenrouterAdapter":
        """Construct the underlying ``ChatOpenAI`` with OpenRouter-catalog-gated
        kwargs, then wrap it. ``max_tokens``/``reasoning`` are sent only when the
        model's OpenRouter catalog entry advertises support (or the catalog is
        unavailable, in which case we stay permissive).

        ``ChatOpenAI`` and ``supports_parameter`` are imported here (not at module
        top) so tests can monkeypatch them at their source on every call.
        """
        from langchain_openai import ChatOpenAI as _ChatOpenAI

        from ziro.llm.providers.openrouter.catalog import supports_parameter

        kwargs: dict = {}
        if params.max_tokens and supports_parameter(model, "max_tokens") is not False:
            kwargs["max_completion_tokens"] = params.max_tokens
        effort = (params.reasoning_effort or "").strip().lower()
        if effort == "off":
            effort = ""
        if effort and supports_parameter(model, "reasoning") is not False:
            kwargs["extra_body"] = {"reasoning": {"effort": effort}}
        if params.temperature is not None:
            kwargs["temperature"] = params.temperature

        chat_model = _ChatOpenAI(
            model=model,
            api_key=SecretStr(connection.api_key),
            base_url=connection.base_url,
            default_headers=connection.headers or {},
            **kwargs,
        )
        return cls(chat_model, retry_cfg)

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
        return dedupe_stream_metadata(self._runnable.invoke(messages, config))

    async def ainvoke(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> BaseMessage:
        return dedupe_stream_metadata(await self._runnable.ainvoke(messages, config))

    def stream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> Iterator[BaseMessageChunk]:
        yield from self._runnable.stream(messages, config)

    async def astream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> AsyncIterator[BaseMessageChunk]:
        async for chunk in self._runnable.astream(messages, config):
            yield chunk

    def bind_tools(self, tools: list[BaseTool]) -> "OpenrouterAdapter":
        bound = self._chat_model.bind_tools(tools)
        new = OpenrouterAdapter.__new__(OpenrouterAdapter)
        new._chat_model = self._chat_model
        new._retry_cfg = self._retry_cfg
        new._runnable = apply_retry(bound, self._retry_cfg)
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
