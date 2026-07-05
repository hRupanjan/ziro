"""The post-turn memory reflection node (mirrors compaction/node.py).

Runs once per completed turn, on the terminal edge to ``END`` (after the agent's
final reply is finalized). It is a near-free no-op on most turns: it advances a
per-thread counter and only fires the consolidation LLM every ``reflect_every_k``
turns or when the active-record count exceeds ``reflect_record_threshold``.

The node mutates the **store** (user-scoped, persistent) and returns only the
``reflect_turn_count`` state delta. It never returns ``messages``, so it can
never corrupt the conversation or the user-visible reply.
"""

from __future__ import annotations

from collections.abc import Callable

from langchain_core.runnables import RunnableConfig
from langgraph.store.base import BaseStore
from loguru import logger

from ziro.graph.state import AgentState
from ziro.memory.models import MemoryConfig
from ziro.memory.reflection import ReflectFn
from ziro.memory.store import MemoryStore


def make_reflect_memory_node(
    reflector: ReflectFn | None, cfg: MemoryConfig, store: BaseStore
) -> Callable[[AgentState, RunnableConfig], dict]:
    def reflect_memory_node(state: AgentState, config: RunnableConfig) -> dict:
        if not cfg.enabled or reflector is None:
            return {}  # master flag off → today's behavior

        count = (state.get("reflect_turn_count", 0) or 0) + 1

        user_id = config["configurable"].get("user_id", "default")
        agent_id = config["configurable"].get("agent_id", "default")
        mem = MemoryStore(store, cfg, user_id, agent_id)
        active = [r for r in mem.all_records() if r.superseded_by is None]

        # Gate: only run the LLM every K turns OR when records pile up.
        due = (count % cfg.reflect_every_k == 0) or (
            len(active) > cfg.reflect_record_threshold
        )
        if not due:
            return {"reflect_turn_count": count}  # cheap no-op (count only)

        try:
            consolidated = reflector(mem.all_records())  # incl. tombstones, stable ids
            mem.apply_reflection(consolidated)
            superseded = sum(1 for r in consolidated if r.superseded_by)
            logger.info(
                "reflect_memory fired turn={} records={} superseded={}",
                count,
                len(consolidated),
                superseded,
            )
        except Exception as exc:  # noqa: BLE001 — never fail the user's turn
            logger.warning("reflect_memory failed; skipping consolidation: {}", exc)

        return {"reflect_turn_count": count}

    return reflect_memory_node
