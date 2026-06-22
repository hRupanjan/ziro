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
    reserved_output_tokens: int = 4096   # carve-out for the model's reply
    schema_headroom_pct: float = 0.05    # cushion for system prompt + bound tool schemas

    # --- Window resolution ---
    model_context_window: int | None = None   # explicit override; null → resolve from OpenRouter
    default_context_window: int = 32000        # fallback when resolution fails
    absolute_trigger_cap: int | None = None    # optional cost cap: effective = min(pct-budget, cap)

    # --- Retention / strategy ---
    keep_recent_min: int = 6             # always retain >= this many recent messages
    max_tool_message_tokens: int | None = 4000  # Phase 1 guard: cap a single ToolMessage at ingestion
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
