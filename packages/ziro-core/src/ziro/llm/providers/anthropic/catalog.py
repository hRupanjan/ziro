"""Anthropic capability source — live model list (/v1/models) + a documented
fallback for the two capabilities the API does not expose (context / max-output)."""

from __future__ import annotations

import json
import os
import time
from typing import Literal

from ziro.core.paths import resolve_user_data_dir
from ziro.secrets import get_secret

# Documented FALLBACK — context/max are NOT in Anthropic's /v1/models response.
# model id → (context_length, max_output_tokens). Update from published docs.
_FALLBACK: dict[str, tuple[int, int]] = {
    "claude-opus-4-8": (200_000, 32_000),
    "claude-sonnet-5": (200_000, 64_000),
    "claude-haiku-4-5": (200_000, 32_000),
}

_CACHE_PATH = resolve_user_data_dir() / "anthropic_model_catalog.json"
_CACHE_TTL_S = 24 * 3600
_MODELS: list[str] | None = None  # process cache; None = not yet loaded


def _fetch_models() -> list[str]:
    """Fetch the live model id list from Anthropic (needs a key). Network-guarded."""
    try:
        import httpx

        key = get_secret("ANTHROPIC_API_KEY")
        if not key:
            return []
        resp = httpx.get(
            "https://api.anthropic.com/v1/models",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
            timeout=5.0,
        )
        resp.raise_for_status()
        return [
            m["id"] for m in resp.json().get("data", [])
            if isinstance(m, dict) and isinstance(m.get("id"), str)
        ]
    except Exception:  # noqa: BLE001 — a catalog read must never crash a build/turn
        return []


def _read_disk() -> list[str] | None:
    try:
        if (time.time() - os.path.getmtime(_CACHE_PATH)) > _CACHE_TTL_S:
            return None
        return json.loads(_CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _write_disk(models: list[str]) -> None:
    try:
        _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _CACHE_PATH.write_text(json.dumps(models), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def list_model_ids() -> list[str]:
    """Sorted Anthropic model ids — disk-cached (24h), live fetch on miss, and the
    documented fallback keys when offline / no key."""
    global _MODELS
    if _MODELS is None:
        disk = _read_disk()
        if disk is not None:
            _MODELS = disk
        else:
            _MODELS = _fetch_models()
            if _MODELS:
                _write_disk(_MODELS)
    return sorted(_MODELS) if _MODELS else sorted(_FALLBACK)


def reset_cache() -> None:
    global _MODELS
    _MODELS = None


class AnthropicCapabilities:
    """Implements ``ziro.llm.models.CapabilitySource`` — live model list + a
    documented fallback for the two capabilities the API doesn't expose."""

    answers_from: Literal["catalog", "fallback"] = "fallback"

    def list_models(self) -> list[str]:
        return list_model_ids()

    def context_length(self, model: str) -> int | None:
        row = _FALLBACK.get(model)
        return row[0] if row else None

    def max_completion_tokens(self, model: str) -> int | None:
        row = _FALLBACK.get(model)
        return row[1] if row else None

    def supports_parameter(self, model: str, parameter: str) -> bool | None:
        # Anthropic always needs max_tokens and supports thinking (reasoning) and tools.
        if parameter in ("max_tokens", "reasoning", "tools"):
            return True
        return None

    def input_modalities(self, model: str) -> frozenset[str] | None:
        return frozenset({"text", "image", "file"})
