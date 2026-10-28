"""LLMAdapter: the interface every LLM call in the codebase goes through.

Wraps a LangChain-compatible ``Runnable`` internally so ``bind_tools``,
per-token streaming, and Langfuse tracing keep working with LangGraph
unchanged — callers never touch the underlying provider SDK directly.
``config`` passthrough on every method is load-bearing: LangGraph's
``stream_mode="messages"`` token streaming and the Langfuse callback handler
both depend on the ``RunnableConfig`` reaching the underlying chat model.
"""

from __future__ import annotations

import hashlib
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


_SESSION_PLACEHOLDERS = ("{thread_id}", "{session_id}")


def split_session_headers(headers: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """Split connection headers into (static, per-request templates). A value
    holding ``{thread_id}`` (alias ``{session_id}``) is a template, filled per
    call by ``session_headers``; everything else is a plain default header."""
    static: dict[str, str] = {}
    templates: dict[str, str] = {}
    for key, value in headers.items():
        target = templates if any(p in value for p in _SESSION_PLACEHOLDERS) else static
        target[key] = value
    return static, templates


def session_headers(
    templates: dict[str, str], config: RunnableConfig | None, fallback_id: str
) -> dict[str, str]:
    """Fill header templates from the call's thread id. Calls made outside a
    graph turn (thread titles, compaction summaries) carry no thread id and get
    ``fallback_id``, one stable id per adapter, so a gateway that requires the
    header never sees a request without it."""
    configurable = (config or {}).get("configurable") or {}
    sid = str(configurable.get("thread_id") or fallback_id)
    return {
        key: value.replace("{thread_id}", sid).replace("{session_id}", sid)
        for key, value in templates.items()
    }


def cache_routing_key(config: RunnableConfig | None, fallback_id: str) -> str:
    """F54: the provider cache routing key for a call, the root of the thread's
    ``forked_from`` chain so a fork shares its origin's prefix cache. Calls with
    no thread id get ``fallback_id``; an unreadable index falls back to the id.

    Sent hashed: thread ids can carry the local user or agent names
    (``job::<user>::..``, ``..::sub::<agent>::..``) or any SDK caller string,
    and a raw non-ASCII id would break the ``x-session-id`` header."""
    configurable = (config or {}).get("configurable") or {}
    key = str(configurable.get("thread_id") or "")
    if not key:
        key = fallback_id
    else:
        try:
            from ziro.state.threads_index import fork_root

            key = fork_root(key)
        except Exception:
            pass
    return hashlib.sha256(f"ziro-cache-routing:v1:{key}".encode()).hexdigest()[:32]


def routing_hints_enabled() -> bool:
    """F54: ``models.yaml`` ``cache: {routing_hints: false}`` turns the cache
    routing hints off; on by default."""
    from ziro.core.config import load_models_config

    # Anything but a real boolean true (e.g. a quoted "false") reads as off.
    return load_models_config().cache.get("routing_hints", True) is True


class LLMAdapter(ABC):
    """Provider-agnostic chat-model interface."""

    @classmethod
    def supported_efforts(cls, model: str) -> frozenset[str]:
        """Reasoning effort levels accepted by the provider adapter."""
        return frozenset({"off", "low", "medium", "high"})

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
