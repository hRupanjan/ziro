"""AnthropicAdapter — INERT reference scaffold. NOT wired to any SDK.

This file shows the exact shape a native Anthropic adapter takes so a developer
can fill it in. Every real SDK touch-point is marked ``# WIRE HERE``. Nothing here
runs: the class is not registered (see ``ziro.llm.registry._PROVIDERS``), and its
call methods raise ``NotImplementedError``.

To wire it: install the ``anthropic`` SDK, uncomment the ``# WIRE HERE`` blocks,
implement the method bodies, set ``stub=False`` in ``__init__.py``'s ``PROVIDER``,
and uncomment the registry line in ``ziro.llm.registry``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, BaseMessageChunk
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool

from ziro.core.retry import RetryConfig
from ziro.llm.adapter import LLMAdapter
from ziro.llm.models import Connection, GenParams

_STUB_MSG = "anthropic adapter is a scaffold — see the WIRE HERE markers to implement"


class AnthropicAdapter(LLMAdapter):
    def __init__(self, chat_client, retry_cfg: RetryConfig | None = None):
        self._client = chat_client
        self._retry_cfg = retry_cfg or RetryConfig()

    @classmethod
    def build(
        cls,
        *,
        model: str,
        connection: Connection,
        params: GenParams,
        retry_cfg: RetryConfig | None = None,
    ) -> "AnthropicAdapter":
        # WIRE HERE: build the native client, e.g.
        #   from langchain_anthropic import ChatAnthropic
        #   client = ChatAnthropic(
        #       model=model,
        #       api_key=connection.api_key,
        #       max_tokens=params.max_tokens,
        #       thinking={"type": "enabled"} if params.reasoning_effort else None,
        #   )
        #   return cls(client, retry_cfg)
        raise NotImplementedError(_STUB_MSG)

    @property
    def model(self) -> str:
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE: return self._client.model

    def invoke(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> BaseMessage:
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE: return self._client.invoke(messages, config)

    async def ainvoke(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> BaseMessage:
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE: return await self._client.ainvoke(...)

    def stream(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> Iterator[BaseMessageChunk]:
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE: yield from self._client.stream(...)

    def astream(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> AsyncIterator[BaseMessageChunk]:
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE: async for c in self._client.astream(...): yield c

    def bind_tools(self, tools: list[BaseTool]) -> "AnthropicAdapter":
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE: wrap self._client.bind_tools(tools)

    def context_window(self) -> int | None:
        # WIRE HERE (optional): delegate to AnthropicCapabilities().context_length(self.model)
        raise NotImplementedError(_STUB_MSG)

    def max_output_tokens(self) -> int | None:
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE

    def supports(self, parameter: str) -> bool | None:
        raise NotImplementedError(_STUB_MSG)  # WIRE HERE
