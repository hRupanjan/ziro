"""Context-window resolution + token-budget math.

The codebase has no source of truth for the context window — the model is only
the ``OPENROUTER_MODEL`` (or per-agent ``meta.yaml``) string. Resolution order:

0. ``cfg.window_cap`` (agent ``autoCompactWindow``) only ever lowers the result of 1-3.
1. ``cfg.model_context_window`` override (deterministic, offline, testable).
2. OpenRouter ``/models`` lookup (cached, network-guarded) — auto-tracks swaps.
3. ``cfg.default_context_window`` — conservative fallback; never crash, never
   assume a window we don't have (a wrong-too-large window is the dangerous case).

The window is resolved *once* at graph build and passed into the node, so
resolution never blocks a turn.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from loguru import logger

from ziro.compaction.models import CompactionConfig

# Fallback output reservation when neither an explicit value nor the model's
# OpenRouter ``max_completion_tokens`` is available.
DEFAULT_RESERVED_OUTPUT = 4096


def _lookup_openrouter_window(model: str, provider: str | None = None) -> int | None:
    """Best-effort fetch of a model's context_length via the capability facade.

    Provider-neutral (``provider=None`` → the default provider). Network-guarded
    in the underlying catalog: any failure yields ``None`` so the caller falls
    through to the configured default.
    """
    from ziro.llm.capabilities import get_context_length

    return get_context_length(model, provider)


def resolve_context_window(
    model: str, cfg: CompactionConfig, provider: str | None = None
) -> int:
    """Resolve the active model's context window (override → lookup → default)."""
    window = _resolve_window(model, cfg, provider)
    return window if cfg.window_cap is None else min(window, cfg.window_cap)


def _resolve_window(model: str, cfg: CompactionConfig, provider: str | None) -> int:
    if cfg.model_context_window is not None:
        return cfg.model_context_window
    looked_up = _lookup_openrouter_window(model, provider)
    if looked_up is not None:
        return looked_up
    logger.info(
        "compaction: context window for '{}' unresolved; using default {}",
        model,
        cfg.default_context_window,
    )
    return cfg.default_context_window


def resolve_output_budget(
    model: str | None, cfg: CompactionConfig, provider: str | None = None
) -> int:
    """Tokens to reserve for the model's reply — and the ``max_tokens`` to send it.

    One number drives both sides so what we carve out of the input budget equals
    what the model is actually allowed to emit. Resolution:

    - **Explicit** (``reserved_output_tokens`` set): honored, but never above the
      model's hard ``max_completion_tokens`` ceiling (an over-large request is
      the dangerous case — it gets rejected or silently truncated).
    - **Auto** (``reserved_output_tokens`` is null): derive from the model's
      ``max_completion_tokens``, clamped down to ``auto_output_ceiling`` and to a
      quarter of the context window, so a model with a huge cap doesn't starve
      the input budget on a small window.
    - **Unknown model** (catalog miss / offline): explicit value as-is, else the
      conservative ``DEFAULT_RESERVED_OUTPUT``.
    """
    from ziro.llm.capabilities import get_max_completion_tokens

    model_max = get_max_completion_tokens(model, provider) if model else None

    if cfg.reserved_output_tokens is not None:
        if model_max:
            return min(cfg.reserved_output_tokens, model_max)
        return cfg.reserved_output_tokens

    if model_max:
        # A known window only: the fallback default is a guess, too small to clamp by.
        window = cfg.model_context_window or (_lookup_openrouter_window(model, provider) if model else None)
        if window and cfg.window_cap is not None:
            window = min(window, cfg.window_cap)
        budget = min(model_max, cfg.auto_output_ceiling)
        return min(budget, window // 4) if window else budget
    return DEFAULT_RESERVED_OUTPUT


def resolve_tool_message_cap(
    window: int,
    cfg: CompactionConfig,
    model: str | None = None,
    provider: str | None = None,
) -> int | None:
    """Effective per-ToolMessage ingestion cap, tightened for the model's window.

    The minimum of the fixed ``max_tool_message_tokens`` and (when configured) a
    fraction of the usable input budget. Returns ``None`` (cap off) only when
    neither bound is set — preserving today's "uncapped" behaviour.
    """
    caps: list[int] = []
    if cfg.max_tool_message_tokens:
        caps.append(cfg.max_tool_message_tokens)
    if cfg.max_tool_message_pct:
        caps.append(
            int(usable_input_budget(window, cfg, model, provider) * cfg.max_tool_message_pct)
        )
    caps = [c for c in caps if c > 0]
    return min(caps) if caps else None


def usable_input_budget(
    window: int,
    cfg: CompactionConfig,
    model: str | None = None,
    provider: str | None = None,
) -> int:
    """Window minus the room the reply and non-``messages`` request parts need."""
    reserved = resolve_output_budget(model, cfg, provider)
    headroom = math.ceil(window * cfg.schema_headroom_pct)
    return max(0, window - reserved - headroom)


def trigger_tokens(
    window: int,
    cfg: CompactionConfig,
    model: str | None = None,
    provider: str | None = None,
) -> int:
    """High-water mark: compact when the whole request exceeds this."""
    pct_budget = int(usable_input_budget(window, cfg, model, provider) * cfg.trigger_pct)
    if cfg.absolute_trigger_cap:
        return min(pct_budget, cfg.absolute_trigger_cap)
    return pct_budget


def target_tokens(
    window: int,
    cfg: CompactionConfig,
    model: str | None = None,
    provider: str | None = None,
) -> int:
    """Low-water mark: drop oldest messages until the retained request is under this.

    When ``absolute_trigger_cap`` clamps the trigger, the target scales with it
    (same target/trigger ratio). Left at the window percentage it sat far above
    a small cap, so compaction fired every turn and dropped nothing."""
    pct_target = int(usable_input_budget(window, cfg, model, provider) * cfg.target_pct)
    if cfg.absolute_trigger_cap:
        trig = trigger_tokens(window, cfg, model, provider)
        return min(pct_target, int(trig * cfg.target_pct / cfg.trigger_pct))
    return pct_target


# --- F16 Context Progress Bar: a read-only budget snapshot for the TUI meter. ---


@dataclass(frozen=True)
class BudgetGauge:
    """A read-only snapshot of where a turn sits relative to the compaction line.

    Everything here is derived from the SAME functions the compaction node uses
    (``usable_input_budget`` / ``trigger_tokens``), so the meter and the real
    trigger can never disagree.
    """

    used: int            # tokens currently in the request (from stream usage)
    usable: int          # usable_input_budget(window, cfg, model)
    trigger: int         # trigger_tokens(window, cfg, model) — the compaction line
    window: int          # resolved context window for the active model

    @property
    def used_pct(self) -> float:
        """Fraction of the usable input budget consumed (0.0–…; may exceed 1.0)."""
        return self.used / self.usable if self.usable > 0 else 0.0

    @property
    def trigger_pct(self) -> float:
        """The compaction line as a fraction of the usable budget (== cfg.trigger_pct
        unless absolute_trigger_cap is in play)."""
        return self.trigger / self.usable if self.usable > 0 else 0.0


def resolve_budget_gauge(
    used_tokens: int,
    model: str | None,
    cfg: CompactionConfig,
    provider: str | None = None,
) -> BudgetGauge:
    """Bundle the meter's denominator + trip-line for ``used_tokens``.

    Pure + cheap: one window resolution (cached after first lookup) + arithmetic.
    Shares this file (and therefore the resolution order) with the real trigger,
    so the bar's red line is exactly ``trigger_tokens`` — single source of truth.
    """
    window = resolve_context_window(model or "", cfg, provider)
    usable = usable_input_budget(window, cfg, model, provider)
    trigger = trigger_tokens(window, cfg, model, provider)
    return BudgetGauge(used=used_tokens, usable=usable, trigger=trigger, window=window)
