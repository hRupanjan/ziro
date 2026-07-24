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


class SubagentModelDefault(BaseModel):
    """A provider's default model candidates + reasoning effort for one
    subagent id (or the ``"default"`` fallback key) in ``model_defaults``.
    ``model`` is ordered, first-preferred; each entry may be a ${TIER_MODEL}
    token or a literal model id (resolved by
    ``orchestrator.resolve_subagent_run_config``)."""

    model: list[str] = []
    reasoning_effort: str | None = None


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
    # Background execution (TUI-only; headless falls back to blocking — the event
    # loop dies at turn end there, so a detached task would have nothing to poll).
    # Off ⇒ spawn_subagent_bg/read_subagent_bg/kill_subagent_bg are not registered.
    enable_background: bool = False      # gate the bg spawn tools
    max_background: int = 4              # cap on concurrent detached children/thread
    # Phase 2 completion push (TUI). notify_on_completion off ⇒ poll-only (no
    # notice). On ⇒ a finished bg subagent writes a transcript notice. auto_reinvoke
    # off (default) ⇒ notice only, the model acts on the user's next turn; on ⇒ an
    # event-driven turn fires immediately (Claude-Code parity — the agent speaks
    # unprompted and spends tokens, so it is opt-in).
    notify_on_completion: bool = True
    auto_reinvoke: bool = False
    inherit_permissions: bool = True     # intersect child rights with parent's (F06)
    child_recursion_count_default: int = 25  # child graph recursion_limit (ainvoke)
    transcript_max_chars: int = 20000    # cap returned by get_subagent_transcript
    # subagent_id (or "default") -> provider -> model candidates + reasoning
    # effort. Precedence in orchestrator.resolve_subagent_run_config: the
    # subagent's own .agent.md field > model_defaults[agent_id][provider] >
    # model_defaults["default"][provider] > tier fallback (${EXECUTION_MODEL}).
    model_defaults: dict[str, dict[str, SubagentModelDefault]] = {}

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
