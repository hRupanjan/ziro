from __future__ import annotations

from collections.abc import Awaitable, Callable

from langchain_core.runnables import RunnableConfig
from loguru import logger

from ziro.core.aio import call
from ziro.graph.state import AgentState
from ziro.memory.models import MemoryConfig
from ziro.memory.provider import MaintainableMemoryProvider, MemoryProvider
from ziro.memory.scopes import agent_scope, resolve_scopes
from ziro.sources import ProfileLike


def make_reflect_memory_node(
    provider: MemoryProvider | None,
    cfg: MemoryConfig,
    profile: ProfileLike,
) -> Callable[[AgentState, RunnableConfig], Awaitable[dict[str, object]]]:
    async def reflect_memory_node(state: AgentState, config: RunnableConfig) -> dict[str, object]:
        if not cfg.enabled or provider is None:
            return {}

        count = (state.get("reflect_turn_count", 0) or 0) + 1
        scopes = resolve_scopes(config, profile, cfg)
        current_agent_scope = agent_scope(config.get("configurable", {}), profile.agent_id)
        due = count % cfg.reflect_every_k == 0
        from ziro.memory.ziro_provider import ZiroMemoryProvider

        if isinstance(provider, ZiroMemoryProvider):
            active_count = await call(provider.active_count, current_agent_scope)
            due = due or active_count > cfg.reflect_record_threshold
        if due and isinstance(provider, MaintainableMemoryProvider):
            try:
                await provider.maintain(scopes)
            except Exception as exc:  # noqa: BLE001
                logger.warning("reflect_memory failed; skipping consolidation: {}", exc)
        return {"reflect_turn_count": count}

    return reflect_memory_node
