"""AnthropicAdapter: the LLMAdapter backed by langchain-anthropic's ChatAnthropic.

Mirrors OpenrouterAdapter (retry applied once at construction / re-applied on
bind_tools). ``ChatAnthropic`` is imported function-locally in ``build()`` so the
SDK loads only when a turn builds an adapter — reads of the registry / catalog
stay torch-free."""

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
from ziro.llm.providers.anthropic.catalog import AnthropicCapabilities

_CAPS = AnthropicCapabilities()
# Current Anthropic thinking API (Claude 4.5/5): adaptive thinking + effort control
# (output_config.effort). The older thinking={"type":"enabled","budget_tokens":N} is
# REJECTED by these models ("thinking.type.enabled is not supported for this model").
_THINKING_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})


class AnthropicAdapter(LLMAdapter):
    @classmethod
    def supported_efforts(cls, model: str) -> frozenset[str]:
        return frozenset({"off", "low", "medium", "high", "xhigh", "max"})

    def __init__(
        self,
        chat_client,
        retry_cfg: RetryConfig | None = None,
        header_templates: dict[str, str] | None = None,
    ):
        self._chat_client = chat_client
        self._retry_cfg = retry_cfg or RetryConfig()
        self._runnable: Runnable = apply_retry(chat_client, self._retry_cfg)
        # Per-request headers filled from the call's thread id; see split_session_headers.
        self._header_templates = dict(header_templates or {})
        self._fallback_session = uuid.uuid4().hex

    def _call_kwargs(self, config: RunnableConfig | None) -> dict:
        if not self._header_templates:
            return {}
        return {"extra_headers": session_headers(self._header_templates, config, self._fallback_session)}

    @classmethod
    def build(
        cls, *, model: str, connection: Connection, params: GenParams,
        retry_cfg: RetryConfig | None = None,
    ) -> "AnthropicAdapter":
        from langchain_anthropic import ChatAnthropic

        # Anthropic REQUIRES max_tokens.
        max_tokens = params.max_tokens or _CAPS.max_completion_tokens(model) or 4096
        kwargs: dict = {}
        effort = (params.reasoning_effort or "").strip().lower()
        if effort in _THINKING_EFFORTS:
            # Adaptive thinking + effort control — the API these models accept.
            kwargs["thinking"] = {"type": "adaptive"}
            kwargs["output_config"] = {"effort": effort}
        elif params.temperature is not None:
            # temperature is disallowed together with thinking, so only when off.
            kwargs["temperature"] = params.temperature
        if connection.base_url:
            kwargs["base_url"] = connection.base_url
        static, templates = split_session_headers(connection.headers or {})
        if static:
            kwargs["default_headers"] = static

        chat_client = ChatAnthropic(  # type: ignore[call-arg]  # model/max_tokens are pydantic-aliased fields the stubs miss
            model=model,
            api_key=SecretStr(connection.api_key),
            max_tokens=max_tokens,
            **kwargs,
        )
        return cls(chat_client, retry_cfg, templates)

    @property
    def model(self) -> str:
        return self._chat_client.model

    @property
    def chat_client(self):
        """Escape hatch to the raw, un-retried client — for introspection/tests."""
        return self._chat_client

    @property
    def runnable(self) -> Runnable:
        return self._runnable

    def invoke(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> BaseMessage:
        return self._runnable.invoke(messages, config, **self._call_kwargs(config))

    async def ainvoke(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> BaseMessage:
        return await self._runnable.ainvoke(messages, config, **self._call_kwargs(config))

    def stream(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> Iterator[BaseMessageChunk]:
        yield from self._runnable.stream(messages, config, **self._call_kwargs(config))

    async def astream(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> AsyncIterator[BaseMessageChunk]:
        async for chunk in self._runnable.astream(messages, config, **self._call_kwargs(config)):
            yield chunk

    def bind_tools(self, tools: list[BaseTool]) -> "AnthropicAdapter":
        bound = self._chat_client.bind_tools(tools)
        new = AnthropicAdapter.__new__(AnthropicAdapter)
        new._chat_client = self._chat_client
        new._retry_cfg = self._retry_cfg
        new._runnable = apply_retry(bound, self._retry_cfg)
        new._header_templates = self._header_templates
        new._fallback_session = self._fallback_session
        if hasattr(self, "_ziro_build"):
            setattr(new, "_ziro_build", getattr(self, "_ziro_build"))
        return new

    def context_window(self) -> int | None:
        return _CAPS.context_length(self.model)

    def max_output_tokens(self) -> int | None:
        return _CAPS.max_completion_tokens(self.model)

    def supports(self, parameter: str) -> bool | None:
        return _CAPS.supports_parameter(self.model, parameter)
