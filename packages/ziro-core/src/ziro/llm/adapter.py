"""LLMAdapter: the interface every LLM call in the codebase goes through.

Wraps a LangChain-compatible ``Runnable`` internally so ``bind_tools``,
per-token streaming, and Langfuse tracing keep working with LangGraph
unchanged — callers never touch the underlying provider SDK directly.
``config`` passthrough on every method is load-bearing: LangGraph's
``stream_mode="messages"`` token streaming and the Langfuse callback handler
both depend on the ``RunnableConfig`` reaching the underlying chat model.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Iterator
from typing import TYPE_CHECKING

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, BaseMessageChunk
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool

from ziro.core.retry import RetryConfig

if TYPE_CHECKING:
    from ziro.llm.models import Connection, GenParams


_REPEATED = re.compile(r"^(.+?)\1+$")
_PER_CHUNK_KEYS = ("finish_reason", "native_finish_reason", "model_name")


def dedupe_stream_metadata(message: BaseMessage) -> BaseMessage:
    """Undo langchain's string concatenation of per-chunk metadata.

    OpenRouter sends ``finish_reason`` (and langchain attaches ``model_name``)
    on both the last content chunk and the usage chunk. Merging streamed chunks
    joins equal strings, so ``"stop"`` arrives as ``"stopstop"`` and an error
    as ``"errorerror"``, which an ``== "error"`` check never matches.
    """
    md = getattr(message, "response_metadata", None)
    if isinstance(md, dict):
        for key in _PER_CHUNK_KEYS:
            value = md.get(key)
            if isinstance(value, str) and (m := _REPEATED.match(value)):
                md[key] = m.group(1)
    return message


class LLMAdapter(ABC):
    """Provider-agnostic chat-model interface."""

    @abstractmethod
    def invoke(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> BaseMessage:
        """Run one turn, blocking, and return the final message."""

    @abstractmethod
    async def ainvoke(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> BaseMessage:
        """Async counterpart to ``invoke``."""

    @abstractmethod
    def stream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> Iterator[BaseMessageChunk]:
        """Yield the reply token-by-token (sync)."""

    @abstractmethod
    def astream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None
    ) -> AsyncIterator[BaseMessageChunk]:
        """Yield the reply token-by-token (async)."""

    @abstractmethod
    def bind_tools(self, tools: list[BaseTool]) -> "LLMAdapter":
        """Return a NEW adapter instance with ``tools`` bound (immutable)."""

    @property
    @abstractmethod
    def model(self) -> str:
        """The resolved model id this adapter is configured for."""

    @abstractmethod
    def context_window(self) -> int | None:
        """The model's context window in tokens, or ``None`` if unknown."""

    @abstractmethod
    def max_output_tokens(self) -> int | None:
        """The model's hard reply-length ceiling, or ``None`` if unknown."""

    @abstractmethod
    def supports(self, parameter: str) -> bool | None:
        """Whether the model accepts request ``parameter`` (``None`` = unknown)."""

    @classmethod
    @abstractmethod
    def build(
        cls,
        *,
        model: str,
        connection: "Connection",
        params: "GenParams",
        retry_cfg: RetryConfig | None = None,
    ) -> "LLMAdapter":
        """Construct an adapter from a resolved Connection + GenParams."""
