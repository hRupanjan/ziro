"""Context-window resolution + token-budget math.

The codebase has no source of truth for the context window — the model is only
the ``OPENROUTER_MODEL`` (or per-agent ``meta.yaml``) string. Resolution order:

1. ``cfg.model_context_window`` override (deterministic, offline, testable).
2. OpenRouter ``/models`` lookup (cached, network-guarded) — auto-tracks swaps.
3. ``cfg.default_context_window`` — conservative fallback; never crash, never
   assume a window we don't have (a wrong-too-large window is the dangerous case).

The window is resolved *once* at graph build and passed into the node, so
resolution never blocks a turn.
"""

from __future__ import annotations

import math

from loguru import logger

from app.compaction.models import CompactionConfig

# Cache of model id → context_length from the OpenRouter /models endpoint.
_WINDOW_CACHE: dict[str, int] = {}


def _lookup_openrouter_window(model: str) -> int | None:
    """Best-effort fetch of a model's context_length from OpenRouter.

    Network-guarded: any failure (no key, offline, unknown alias, malformed
    payload) returns ``None`` so the caller falls through to the default. Result
    is cached per process so a thread never re-pays the round-trip.
    """
    if model in _WINDOW_CACHE:
        return _WINDOW_CACHE[model]
    try:
        import httpx

        from app.core.config import OPENROUTER_BASE_URL

        resp = httpx.get(f"{OPENROUTER_BASE_URL}/models", timeout=5.0)
        resp.raise_for_status()
        for entry in resp.json().get("data", []):
            ctx = entry.get("context_length")
            if entry.get("id") == model and isinstance(ctx, int) and ctx > 0:
                _WINDOW_CACHE[model] = ctx
                return ctx
    except Exception as exc:  # noqa: BLE001 — never let resolution break a build
        logger.debug("OpenRouter window lookup failed for {}: {}", model, exc)
    return None


def resolve_context_window(model: str, cfg: CompactionConfig) -> int:
    """Resolve the active model's context window (override → lookup → default)."""
    if cfg.model_context_window is not None:
        return cfg.model_context_window
    looked_up = _lookup_openrouter_window(model)
    if looked_up is not None:
        return looked_up
    logger.info(
        "compaction: context window for '{}' unresolved; using default {}",
        model,
        cfg.default_context_window,
    )
    return cfg.default_context_window


def usable_input_budget(window: int, cfg: CompactionConfig) -> int:
    """Window minus the room the reply and non-``messages`` request parts need."""
    headroom = math.ceil(window * cfg.schema_headroom_pct)
    return max(0, window - cfg.reserved_output_tokens - headroom)


def trigger_tokens(window: int, cfg: CompactionConfig) -> int:
    """High-water mark: compact when the whole request exceeds this."""
    pct_budget = int(usable_input_budget(window, cfg) * cfg.trigger_pct)
    if cfg.absolute_trigger_cap:
        return min(pct_budget, cfg.absolute_trigger_cap)
    return pct_budget


def target_tokens(window: int, cfg: CompactionConfig) -> int:
    """Low-water mark: drop oldest messages until the retained request is under this."""
    return int(usable_input_budget(window, cfg) * cfg.target_pct)
