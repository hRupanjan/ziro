"""LLMAdapter: the interface every LLM call in the codebase goes through.

Wraps a LangChain-compatible ``Runnable`` internally so ``bind_tools``,
per-token streaming, and Langfuse tracing keep working with LangGraph
unchanged — callers never touch the underlying provider SDK directly.
``config`` passthrough on every method is load-bearing: LangGraph's
``stream_mode="messages"`` token streaming and the Langfuse callback handler
both depend on the ``RunnableConfig`` reaching the underlying chat model.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Iterator

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, BaseMessageChunk
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool

from ziro.core.retry import RetryConfig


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
        api_key: str,
        base_url: str,
        headers: dict[str, str] | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        temperature: float | None = None,
        retry_cfg: RetryConfig | None = None,
    ) -> "LLMAdapter":
        """Construct an adapter from raw provider connection parameters."""
