"""Anthropic capability source — INERT reference for the LIVE-first pattern.

Per the design spec's "Live source of truth": the model list must come from
Anthropic's OWN source, not a hand-maintained list. ``list_models()`` marks the
live fetch with ``# WIRE HERE``. Anthropic's models endpoint does NOT return a
context window or max-output, so ``_FALLBACK`` is the ONLY place a static value is
acceptable — a documented last resort for a datum with no live source. Update it
from Anthropic's published model docs, never as the model list itself.
"""

from __future__ import annotations

# Documented FALLBACK — context/max are NOT in Anthropic's /v1/models response.
# model id → (context_length, max_output_tokens). Update from published docs.
_FALLBACK: dict[str, tuple[int, int]] = {
    "claude-opus-4-8": (200_000, 32_000),
    "claude-sonnet-5": (200_000, 64_000),
    "claude-haiku-4-5": (200_000, 32_000),
}


class AnthropicCapabilities:
    """Implements ``ziro.llm.models.CapabilitySource`` — live model list + a
    documented fallback for the two capabilities the API doesn't expose."""

    def list_models(self) -> list[str]:
        # WIRE HERE: fetch Anthropic's own model list, TTL-cached like OpenRouter, e.g.
        #   import httpx
        #   resp = httpx.get("https://api.anthropic.com/v1/models",
        #                    headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
        #   return [m["id"] for m in resp.json()["data"]]
        # While inert (no key/network), fall back to the documented keys so a
        # developer sees the shape:
        return sorted(_FALLBACK)

    def context_length(self, model: str) -> int | None:
        # No live source (not in /v1/models) → documented fallback; None if unknown.
        row = _FALLBACK.get(model)
        return row[0] if row else None

    def max_completion_tokens(self, model: str) -> int | None:
        row = _FALLBACK.get(model)
        return row[1] if row else None

    def supports_parameter(self, model: str, parameter: str) -> bool | None:
        # Reference stub: extend when wiring the real adapter. None = "unknown"
        # so callers stay permissive, matching the OpenRouter convention.
        return None

    def supports_multimodal(self, model: str) -> bool | None:
        # Claude models accept image input; refine per-model when wiring for real.
        return True
