"""Data shapes for the Subagent system (F09).

The policy is *data* (Pydantic), loaded from ``subagent_policy.yaml`` per agent
(per-file fallback, like ``compaction_policy.yaml`` / ``permissions.yaml``).
``SubagentRunRef`` is the tiny parent-side ledger entry; ``SubagentRunResult`` is
the richer orchestrator return that is rendered back into the parent as one
``ToolMessage``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, field_validator
from typing_extensions import TypedDict

Status = Literal["completed", "error", "depth_blocked", "denied", "cap", "recursion"]


class SpawnPolicy(BaseModel):
    """Per-parent subagent rails (``ziro/agents/<id>/subagent_policy.yaml``).

    Defaults are deliberately conservative: a single spawn level (``max_depth=1``
    blocks child→grandchild), parallel fan-out off, and permission inheritance on.
    """

    enabled: bool = True
    allowed_children: list[str] = []     # [] = any enabled profile except self + denylist
    denylist: list[str] = []             # child agent_ids that can never be spawned
    max_depth: int = 1                   # 0 = parent only; child→grandchild blocked at 1
    max_spawns_per_thread: int = 8       # hard cap on total spawns in one parent thread
    enable_parallel: bool = False        # gate dispatch_subagents (fan-out)
    max_parallel: int = 3                # concurrency cap when parallel enabled
    inherit_permissions: bool = True     # intersect child rights with parent's (F06)
    child_recursion_count_default: int = 25  # child graph recursion_limit (ainvoke)
    transcript_max_chars: int = 20000    # cap returned by get_subagent_transcript

    @field_validator("allowed_children", "denylist")
    @classmethod
    def _nonempty(cls, v: list[str]) -> list[str]:
        return [x for x in v if x and x.strip()]


class SubagentRunRef(TypedDict, total=False):
    """Lightweight parent-side record. Full transcript lives in the store."""

    run_id: str
    agent_id: str
    status: str
    summary: str


class SubagentRunResult(BaseModel):
    """The only thing rendered back into the parent (as one ToolMessage)."""

    run_id: str
    agent_id: str
    status: Status
    summary: str
    artifacts: list[str] = []
    error: str | None = None

    def to_ref(self) -> SubagentRunRef:
        return SubagentRunRef(
            run_id=self.run_id,
            agent_id=self.agent_id,
            status=self.status,
            summary=self.summary,
        )
