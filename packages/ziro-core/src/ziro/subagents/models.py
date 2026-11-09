"""Data shapes for the Subagent system (F09).

The policy is *data* (Pydantic), loaded from ``subagent_policy.yaml`` per agent
(per-file fallback, like ``compaction_policy.yaml`` / ``permissions.yaml``).
``SubagentRunRef`` is the tiny parent-side ledger entry; ``SubagentRunResult`` is
the richer orchestrator return that is rendered back into the parent as one
``ToolMessage``.
"""

from __future__ import annotations

import json

from typing import Literal

from loguru import logger
from pydantic import BaseModel, field_validator, model_validator
from typing_extensions import TypedDict

from ziro.core.background import BackgroundMode

Status = Literal["completed", "error", "depth_blocked", "denied", "cap", "recursion"]


class SubagentModelDefault(BaseModel):
    """A provider's default model candidates + reasoning effort for one
    subagent id (or the ``"default"`` fallback key) in ``model_defaults``.
    ``model`` is ordered, first-preferred; each entry may be a ${TIER_MODEL}
    token or a literal model id (resolved by
    ``orchestrator.resolve_subagent_run_config``)."""

    model: list[str] = []
    reasoning_effort: str | None = None


class RoutingPolicy(BaseModel):
    """Provider-neutral limits on the ``route`` a parent passes to a spawn tool
    (``instance:tier``, see ``ziro/subagents/routes.py``)."""

    enabled: bool = True                 # false: any route is refused; effort still accepted
    allowed_providers: list[str] = []    # [] = every credentialed instance
    allowed_tiers: list[str] = []        # [] = every tier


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
    # Foreground/background routing. "auto" honors the model's `background` param;
    # "always" and "never" override it. See ziro/core/background.py. Headless is
    # always equivalent to "never": no event loop survives turn end, so a detached
    # child would have nothing to poll.
    background: BackgroundMode = "auto"
    # Wall-clock budget for a child awaited inline. On expiry the run is left
    # alive and its handle is returned instead (interactive), or killed (headless
    # or background: never).
    timeout_s: float = 300.0
    max_child_requests: int = 50
    max_background: int = 4              # cap on concurrent DETACHED children/thread
    # Phase 2 completion push (TUI). notify_on_completion off ⇒ poll-only (no
    # notice). On ⇒ a finished bg subagent writes a transcript notice. auto_reinvoke
    # off (default) ⇒ notice only, the model acts on the user's next turn; on ⇒ an
    # event-driven turn fires immediately (Claude-Code parity — the agent speaks
    # unprompted and spends tokens, so it is opt-in).
    notify_on_completion: bool = True
    auto_reinvoke: bool = False
    inherit_permissions: bool = True     # no-op: the spawn ceiling always applies (see subagents/ceiling.py)
    child_recursion_count_default: int = 25  # child graph recursion_limit (ainvoke)
    transcript_max_chars: int = 20000    # cap returned by get_subagent_transcript
    # subagent_id (or "default") -> provider -> model candidates + reasoning
    # effort. Precedence in orchestrator.resolve_subagent_run_config: the
    # subagent's own .agent.md field > model_defaults[agent_id][provider] >
    # model_defaults["default"][provider] > tier fallback (${EXECUTION_MODEL}).
    model_defaults: dict[str, dict[str, SubagentModelDefault]] = {}
    # Which routes a parent may pick for a child. Routing changes the child's
    # provider and model only, never its tools or permissions.
    routing: RoutingPolicy = RoutingPolicy()

    @field_validator("allowed_children", "denylist")
    @classmethod
    def _nonempty(cls, v: list[str]) -> list[str]:
        return [x for x in v if x and x.strip()]

    @model_validator(mode="after")
    def _clamp_parallel(self) -> SpawnPolicy:
        """``dispatch_subagents`` detaches its whole batch and relies on the
        parallel semaphore to keep the RUNNING count under ``max_background``.
        That only holds while ``max_parallel <= max_background``, so clamp
        rather than let a config quietly exceed the cap."""
        if self.max_parallel > self.max_background:
            logger.warning(
                "subagent_policy: max_parallel={} exceeds max_background={}; "
                "clamping max_parallel down",
                self.max_parallel,
                self.max_background,
            )
            self.max_parallel = self.max_background
        return self


def cap_text(text: str, max_chars: int | None) -> str:
    """``text`` cut at ``max_chars`` (the policy's ``transcript_max_chars``) with a marker; ``None`` keeps it."""
    if max_chars is None or len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n…(truncated at {max_chars} chars)"


class SubagentRunRef(TypedDict, total=False):
    """Lightweight parent-side record. Full transcript lives in the store."""

    run_id: str
    agent_id: str
    status: str
    summary: str
    structured: dict[str, object] | None


class SubagentRunResult(BaseModel):
    """The only thing rendered back into the parent (as one ToolMessage)."""

    run_id: str
    agent_id: str
    status: Status
    summary: str
    artifacts: list[str] = []
    error: str | None = None
    # Tools the spawn ceiling stripped from this child (sorted); empty when the
    # parent's verdict allowed the whole declared surface.
    withheld: list[str] = []
    # Where the child ran (F43 routes). ``chosen_by`` is "parent" only when the
    # parent passed a route or an effort; the header suffix renders only then.
    route: str | None = None
    effort: str | None = None
    model: str | None = None
    chosen_by: Literal["parent", "default"] = "default"
    # F44: the accepted submit_result arguments when a response_format was in effect.
    structured: dict[str, object] | None = None
    # Total tokens the child's model calls reported (usage_metadata), read from its thread
    # before the thread is dropped; None when there was no checkpoint to read. Kept in the
    # spawn record only: to_ref never shows it to the parent.
    tokens: int | None = None

    def to_ref(self, max_chars: int | None = None) -> SubagentRunRef:
        structured = self.structured
        # over the cap the ToolMessage holds it truncated; a dict cannot be cut, so the ref drops it
        if structured is not None and max_chars is not None and len(json.dumps(structured, ensure_ascii=False)) > max_chars:
            structured = None
        return SubagentRunRef(
            run_id=self.run_id,
            agent_id=self.agent_id,
            status=self.status,
            summary=cap_text(self.summary, max_chars),
            structured=structured,
        )
