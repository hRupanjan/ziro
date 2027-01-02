"""AnthropicAdapter: the LLMAdapter backed by langchain-anthropic's ChatAnthropic.

Mirrors OpenrouterAdapter (retry applied once at construction / re-applied on
bind_tools). ``ChatAnthropic`` is imported function-locally in ``build()`` so the
SDK loads only when a turn builds an adapter — reads of the registry / catalog
stay torch-free."""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator, Iterator, Sequence

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, BaseMessageChunk
from langchain_core.runnables import Runnable, RunnableConfig
from langchain_core.tools import BaseTool
from loguru import logger
from pydantic import SecretStr

from ziro.core.retry import RetryConfig, apply_retry
from ziro.llm import cache
from ziro.llm.adapter import LLMAdapter, session_headers, split_session_headers
from ziro.llm.cache import CacheTtl
from ziro.llm.models import CapabilitySource, Connection, GatedSource, GenParams
from ziro.llm.providers.anthropic.catalog import AnthropicCapabilities

_CAPS = AnthropicCapabilities()
# Current Anthropic thinking API (Claude 4.5/5): adaptive thinking + effort control
# (output_config.effort). The older thinking={"type":"enabled","budget_tokens":N} is
# REJECTED by these models ("thinking.type.enabled is not supported for this model").
_THINKING_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})

_REFUSES_TEMPERATURE = re.compile(
    r"""\btemperature[`'"]? (?:is )?(?:deprecated|not supported|unsupported)\b""", re.IGNORECASE,
)
_REFUSES_DISABLED = re.compile(
    r"""\bthinking cannot be disabled\b|\breasoning_effort ['"]none['"] is not supported\b""", re.IGNORECASE,
)


def mark_messages(messages: Sequence[BaseMessage], ttl: CacheTtl, system_only: bool = False) -> list[BaseMessage]:
    """The messages with the breakpoint ones replaced by marked copies (#208)."""
    out = list(messages)
    for i in cache.breakpoints(out, system_only):
        out[i] = out[i].model_copy(update={"content": cache.mark_content(out[i].content, ttl)})
    return out


class AnthropicAdapter(LLMAdapter):
    client_attr = "_chat_client"
    provider_name = "anthropic"

    @classmethod
    def supported_efforts(cls, model: str) -> frozenset[str]:
        return frozenset({"off", "low", "medium", "high", "xhigh", "max"})

    def __init__(
        self,
        chat_client,
        retry_cfg: RetryConfig | None = None,
        header_templates: dict[str, str] | None = None,
        cache_ttl: CacheTtl | None = None,
        gate: GatedSource | None = None,
    ):
        self._chat_client = chat_client
        self._retry_cfg = retry_cfg or RetryConfig()
        self._runnable: Runnable = apply_retry(chat_client, self._retry_cfg)
        # Per-request headers filled from the call's thread id; see split_session_headers.
        self._header_templates = dict(header_templates or {})
        self._fallback_session = uuid.uuid4().hex
        # #208: the cache setting. Only a tool-bound copy marks: the agent node alone repeats a prefix.
        # The state is a dict so bind copies share the drop.
        self._cache_ttl = cache_ttl
        self._marks = False
        self._uncallable = False
        self._cache_state = {"rejected": False}
        self._limits: CapabilitySource = gate or _CAPS

    def _prepare(self, messages: LanguageModelInput) -> LanguageModelInput:
        """The marked copy to send, or ``messages`` itself when this call carries no marker."""
        if self._cache_ttl is None or not self._marks or self._cache_state["rejected"] or not isinstance(messages, list):
            return messages
        real = [m for m in messages if isinstance(m, BaseMessage)]
        return mark_messages(real, self._cache_ttl, self._uncallable) if len(real) == len(messages) else messages

    def _drop_refused(self, exc: BaseException, marked: bool) -> bool:
        """Retry once per refused field. Bound copies share both the client and the marker state."""
        if marked and cache.rejects_marker(exc):
            if not self._cache_state["rejected"]:
                self._cache_state["rejected"] = True
                logger.warning("{}: endpoint rejected cache_control; sending requests without it", self.model)
            return True
        if getattr(exc, "status_code", None) != 400:
            return False
        message = str(exc)
        if _REFUSES_TEMPERATURE.search(message) and self._chat_client.temperature is not None:
            self._chat_client.temperature = None
            logger.warning("{}: endpoint rejected temperature. Sending requests without it", self.model)
            return True
        if _REFUSES_DISABLED.search(message) and self._chat_client.thinking == {"type": "disabled"}:
            self._chat_client.thinking = None
            logger.warning("{}: endpoint refused to disable thinking. Using its default", self.model)
            return True
        return False

    def _call_kwargs(self, config: RunnableConfig | None) -> dict:
        if not self._header_templates:
            return {}
        return {"extra_headers": session_headers(self._header_templates, config, self._fallback_session)}

    @classmethod
    def build(
        cls, *, model: str, connection: Connection, params: GenParams,
        retry_cfg: RetryConfig | None = None, gate: GatedSource | None = None,
    ) -> "AnthropicAdapter":
        from langchain_anthropic import ChatAnthropic

        # Anthropic REQUIRES max_tokens.
        max_tokens = params.max_tokens or (gate or _CAPS).max_completion_tokens(model) or 4096
        kwargs: dict = {}
        effort = (params.reasoning_effort or "").strip().lower()
        if effort in _THINKING_EFFORTS:
            # Adaptive thinking + effort control — the API these models accept.
            kwargs["thinking"] = {"type": "adaptive"}
            kwargs["output_config"] = {"effort": effort}
        elif params.temperature is not None and (
            gate is None or gate.supports_parameter(model, "temperature") is not False
        ):
            # temperature is disallowed together with thinking, so only when off.
            kwargs["temperature"] = params.temperature
        if gate is not None and effort in ("off", "none") and gate.thinks_by_default(model):
            kwargs["thinking"] = {"type": "disabled"}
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
        return cls(chat_client, retry_cfg, templates, cache.cache_ttl(), gate)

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
        while True:
            sent = self._prepare(messages)
            try:
                return self._runnable.invoke(sent, config, **self._call_kwargs(config))
            except Exception as exc:
                if not self._drop_refused(exc, sent is not messages):
                    raise

    async def ainvoke(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> BaseMessage:
        while True:
            sent = self._prepare(messages)
            try:
                return await self._runnable.ainvoke(sent, config, **self._call_kwargs(config))
            except Exception as exc:
                if not self._drop_refused(exc, sent is not messages):
                    raise

    def stream(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> Iterator[BaseMessageChunk]:
        while True:
            sent = self._prepare(messages)
            started = False
            try:
                for chunk in self._runnable.stream(sent, config, **self._call_kwargs(config)):
                    started = True
                    yield chunk
                return
            except Exception as exc:
                if started or not self._drop_refused(exc, sent is not messages):
                    raise

    async def astream(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> AsyncIterator[BaseMessageChunk]:
        while True:
            sent = self._prepare(messages)
            started = False
            try:
                async for chunk in self._runnable.astream(sent, config, **self._call_kwargs(config)):
                    started = True
                    yield chunk
                return
            except Exception as exc:
                if started or not self._drop_refused(exc, sent is not messages):
                    raise

    def bind_tools(self, tools: list[BaseTool]) -> "AnthropicAdapter":
        return self._bound(tools)

    def bind_tools_uncallable(self, tools: list[BaseTool]) -> "AnthropicAdapter":
        if not tools or self.supports("tool_choice") is False:
            return self.bind_tools([])
        # A dict: langchain reads the string "none" as "call the tool named none".
        new = self._bound(tools, tool_choice={"type": "none"})
        new._uncallable = True
        return new

    def _bound(self, tools: list[BaseTool], **bind_kwargs: dict[str, str]) -> "AnthropicAdapter":
        bound = self._chat_client.bind_tools(tools, **bind_kwargs)
        new = AnthropicAdapter.__new__(AnthropicAdapter)
        new._chat_client = self._chat_client
        new._retry_cfg = self._retry_cfg
        new._runnable = apply_retry(bound, self._retry_cfg)
        new._header_templates = self._header_templates
        new._fallback_session = self._fallback_session
        new._cache_ttl = self._cache_ttl
        new._cache_state = self._cache_state
        new._limits = self._limits
        new._marks = bool(tools)  # without tools the prefix differs from every other call
        new._uncallable = False
        if hasattr(self, "_ziro_build"):
            setattr(new, "_ziro_build", getattr(self, "_ziro_build"))
        return new

    def context_window(self) -> int | None:
        return self._limits.context_length(self.model)

    def max_output_tokens(self) -> int | None:
        return self._limits.max_completion_tokens(self.model)

    def supports(self, parameter: str) -> bool | None:
        return self._limits.supports_parameter(self.model, parameter)
