"""Pydantic config + result types for conversation compaction."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, model_validator


class CompactionConfig(BaseModel):
    """Compaction policy — loaded from ``compaction_policy.yaml`` per agent.

    Percentages are applied to the model's *usable input budget* (window minus
    reserved output + schema headroom), not the raw window, so the trigger can't
    be fooled into overflowing.
    """

    enabled: bool = True                 # master flag: off → feature fully bypassed

    # --- Percentage-of-window triggering ---
    trigger_pct: float = 0.75            # compact when request > this fraction of usable budget
    target_pct: float = 0.50             # compact down toward this fraction (hysteresis)
    # Carve-out for the model's reply. ``null`` → auto-derive from the model's
    # OpenRouter ``max_completion_tokens`` (clamped to ``auto_output_ceiling``);
    # an explicit int overrides but is still clamped to the model's hard ceiling.
    # This single value also becomes the ``max_tokens`` we send the LLM, so the
    # budget we reserve and the budget the model may actually use never diverge.
    reserved_output_tokens: int | None = None
    # Reasoning models spend most of it thinking: DeepSeek V4.1 Flash used 6.5K-8K per
    # coding turn, so 8192 left no room to answer. Also clamped to a quarter of the window.
    auto_output_ceiling: int = 32768     # ceiling applied when auto-deriving the output budget
    schema_headroom_pct: float = 0.05    # cushion for system prompt + bound tool schemas

    # --- Window resolution ---
    window_cap: int | None = None        # only ever LOWERS the resolved window (agent autoCompactWindow)
    model_context_window: int | None = None   # explicit override; null → resolve from OpenRouter
    default_context_window: int = 32000        # fallback when resolution fails
    absolute_trigger_cap: int | None = None    # optional cost cap: effective = min(pct-budget, cap)

    # --- Retention / strategy ---
    keep_recent_min: int = 6             # always retain >= this many recent messages
    max_tool_message_tokens: int | None = 4000  # Phase 1 guard: cap a single ToolMessage at ingestion
    # Optional model-relative ceiling on a single ToolMessage, as a fraction of
    # the usable input budget. When set, the effective cap is the *min* of this
    # and ``max_tool_message_tokens`` — so a big tool dump scales with the model's
    # window instead of a fixed token count (the read-all-files overflow case).
    max_tool_message_pct: float | None = None
    strategy: Literal["hybrid", "trim"] = "hybrid"

    # --- Summarizer ---
    summary_model: str | None = None     # null → reuse the agent's model; allow a cheaper/faster one
    summary_max_tokens: int = 512        # cap on the running summary itself
    extract_facts: bool = False          # Phase 4: push durable facts to long-term store

    @model_validator(mode="after")
    def _check_band(self) -> "CompactionConfig":
        if not 0 < self.target_pct < self.trigger_pct <= 1.0:
            raise ValueError("require 0 < target_pct < trigger_pct <= 1.0")
        if not 0 <= self.schema_headroom_pct < 1.0:
            raise ValueError("require 0 <= schema_headroom_pct < 1.0")
        if self.keep_recent_min < 0:
            raise ValueError("keep_recent_min must be >= 0")
        if self.reserved_output_tokens is not None and self.reserved_output_tokens < 0:
            raise ValueError("reserved_output_tokens must be >= 0 or null (auto)")
        if self.auto_output_ceiling <= 0:
            raise ValueError("auto_output_ceiling must be > 0")
        if self.max_tool_message_pct is not None and not 0 < self.max_tool_message_pct <= 1.0:
            raise ValueError("max_tool_message_pct must be in (0, 1] or null")
        return self


class CompactionResult(BaseModel):
    """Telemetry for a single compaction decision (Phase 3 observability hook)."""

    triggered: bool = False
    window: int = 0
    trigger_tokens: int = 0
    target_tokens: int = 0
    tokens_before: int = 0
    tokens_after: int = 0
    dropped: int = 0
    summarized: bool = False
    summary_len: int = 0

    @property
    def ratio(self) -> float:
        """Fraction of the request retained after compaction (1.0 = unchanged)."""
        if self.tokens_before <= 0:
            return 1.0
        return self.tokens_after / self.tokens_before
