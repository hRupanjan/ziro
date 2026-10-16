from __future__ import annotations

from ziro.context.types import ContextSnapshot, TurnContext


class SkillsContextProvider:
    key = "skills"
    order = 30

    async def snapshot(self, turn: TurnContext) -> ContextSnapshot | None:
        return None
