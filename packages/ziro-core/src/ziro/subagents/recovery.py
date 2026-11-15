"""Children left running when a process died, as the thread-open prompt sees them (F45 6.4)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ziro.graph.approvals import ApprovalQueue, make_ask_human
from ziro.subagents.orchestrator import SpawnContext, _records, _user_of, abandon, orphaned_children, recover

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig

    from ziro.subagents.models import SpawnPolicy


class ChildRecovery:
    """What ``offer_cut_off`` needs to offer, drive or abandon a root thread's orphaned children."""

    def __init__(self, spawn_ctx: SpawnContext, policy: SpawnPolicy, config: RunnableConfig,
                 queue: ApprovalQueue, thread_id: str) -> None:
        self.spawn_ctx, self.policy, self.config, self.queue, self.thread_id = spawn_ctx, policy, config, queue, thread_id

    async def pending(self) -> int:
        return len(await orphaned_children(self.spawn_ctx, self.thread_id, _user_of(self.config)))

    async def recover(self) -> None:
        await recover(self.thread_id, spawn_ctx=self.spawn_ctx, policy=self.policy, config=self.config,
                      ask=make_ask_human(self.queue, scope="session", depth=0, lineage=()))

    async def abandon(self) -> None:
        await abandon(self.thread_id, spawn_ctx=self.spawn_ctx, config=self.config)


def child_recovery(spawn_ctx: SpawnContext | None, profile: object, config: RunnableConfig,
                   queue: ApprovalQueue, thread_id: str) -> ChildRecovery | None:
    """``None`` when there is nothing durable to recover (no spawn records, or subagents are off)."""
    if spawn_ctx is None or _records(spawn_ctx) is None:
        return None
    policy = profile.load_subagent_policy()  # type: ignore[attr-defined]
    return ChildRecovery(spawn_ctx, policy, config, queue, thread_id) if policy.enabled else None
