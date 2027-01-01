"""What a chat holds in place of a model while its provider is signed out, or has no model (F61).

Nothing here can send: no key, no address, no client. The front-ends ask ``connection_problem``
before a turn; this is the net under every other caller (titles, summaries, subagents, an SDK host)."""
from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import TYPE_CHECKING, NoReturn
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, BaseMessageChunk
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool

from ziro.core.retry import RetryConfig
from ziro.llm.adapter import LLMAdapter
from ziro.llm.custom import no_model_text, not_connected_text

if TYPE_CHECKING:
    from ziro.llm.models import Connection, GatedSource, GenParams


class NotConnected(RuntimeError):
    """The provider of this call is signed out. The text is for the user."""


class NotConnectedAdapter(LLMAdapter):
    """Refuses every call."""

    def __init__(self, provider: str, model: str) -> None:
        self.provider = provider
        self._model = model

    @classmethod
    def build(
        cls, *, model: str, connection: Connection, params: GenParams, retry_cfg: RetryConfig | None = None,
        gate: GatedSource | None = None,
    ) -> NotConnectedAdapter:
        raise NotImplementedError("build_adapter makes this one: it needs the provider's name")

    def _refuse(self) -> NoReturn:
        raise NotConnected((not_connected_text if self._model else no_model_text)(self.provider))

    def invoke(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> BaseMessage:
        self._refuse()

    async def ainvoke(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> BaseMessage:
        self._refuse()

    def stream(self, messages: LanguageModelInput, config: RunnableConfig | None = None) -> Iterator[BaseMessageChunk]:
        self._refuse()

    def astream(
        self, messages: LanguageModelInput, config: RunnableConfig | None = None,
    ) -> AsyncIterator[BaseMessageChunk]:
        self._refuse()

    def bind_tools(self, tools: list[BaseTool]) -> NotConnectedAdapter:
        return self

    def bind_tools_uncallable(self, tools: list[BaseTool]) -> NotConnectedAdapter:
        return self

    @property
    def model(self) -> str:
        return self._model

    def context_window(self) -> int | None:
        return None

    def max_output_tokens(self) -> int | None:
        return None

    def supports(self, parameter: str) -> bool | None:
        return None


class SignOutGate(BaseCallbackHandler):
    """Stops an adapter that was built before its provider was signed out, before the request. A
    subagent or a job that still runs holds such an adapter, with the old key in its client."""

    raise_error = True

    def __init__(self, provider: str) -> None:
        from ziro.llm.registry import sign_outs

        self.provider = provider
        self._built_at = sign_outs(provider)

    def on_chat_model_start(
        self, serialized: dict[str, object], messages: list[list[BaseMessage]], *, run_id: UUID, **kwargs: object,
    ) -> None:
        from ziro.llm.registry import sign_outs

        if sign_outs(self.provider) != self._built_at:
            raise NotConnected(not_connected_text(self.provider))
