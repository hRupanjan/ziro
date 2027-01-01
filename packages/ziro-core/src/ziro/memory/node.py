from __future__ import annotations

from collections.abc import Awaitable, Callable

from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import var_child_runnable_config
from loguru import logger

from ziro.core.aio import call
from ziro.graph.state import AgentState
from ziro.memory.extract import schedule_extraction, trace_config
from ziro.memory.models import MemoryConfig
from ziro.memory.provider import MaintainableMemoryProvider, MemoryProvider, Scope
from ziro.memory.scopes import agent_scope, resolve_scopes
from ziro.sources import ProfileLike
from ziro.usage import background_call


MAINTAIN_TIMEOUT_S = 180.0  # a slow model gets longer than an extraction: nothing waits for it

_RUNNING: set[Scope] = set()  # the agent scopes a background consolidation is working on


async def _maintain(
    provider: MaintainableMemoryProvider, scopes: list[Scope], trace: RunnableConfig | None, thread_id: str,
) -> None:
    """Consolidate after the turn has ended, traced on its own (the turn's callbacks belong to a closed run)."""
    var_child_runnable_config.set(RunnableConfig(**{**trace, "run_name": "memory_maintenance"}) if trace else None)
    with background_call(thread_id):
        await provider.maintain(scopes)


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
                if (config.get("configurable") or {}).get("interactive"):
                    # The consolidation is one full model call: a person waiting for the turn to end must not
                    # wait for it. An unattended run awaits it, as its process may end with the turn.
                    if current_agent_scope not in _RUNNING:
                        thread_id = str((config.get("configurable") or {}).get("thread_id") or "")
                        _RUNNING.add(current_agent_scope)
                        task = schedule_extraction(
                            thread_id, _maintain(provider, scopes, trace_config(config), thread_id),
                            timeout=MAINTAIN_TIMEOUT_S)
                        task.add_done_callback(lambda _t: _RUNNING.discard(current_agent_scope))
                else:
                    await provider.maintain(scopes)
            except Exception as exc:  # noqa: BLE001
                logger.warning("reflect_memory failed; skipping consolidation: {}", exc)
        return {"reflect_turn_count": count}

    return reflect_memory_node
