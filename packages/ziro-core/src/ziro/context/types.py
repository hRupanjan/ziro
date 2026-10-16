from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, NotRequired, Protocol, TypedDict

from langchain_core.runnables import RunnableConfig

if TYPE_CHECKING:
    from ziro.sources import ProfileLike
    from ziro.tasks.models import Todo


@dataclass(frozen=True)
class TurnContext:
    config: RunnableConfig
    profile: ProfileLike
    user_message: str
    todos: list[Todo]


@dataclass(frozen=True)
class ContextSnapshot:
    key: str
    version: str
    text: str
    ids: tuple[str, ...] | None = None

    def diff(self, prev: ContextSnapshot | None) -> str | None:
        return None if prev is not None and prev.version == self.version else self.text


class ContextProvider(Protocol):
    key: str
    order: int

    async def snapshot(self, turn: TurnContext) -> ContextSnapshot | None: ...


class ContextPin(TypedDict):
    version: str
    text: str
    ids: NotRequired[list[str]]
