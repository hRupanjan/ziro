"""OpenAI capability source — live model list (``/v1/models``) + a documented
fallback for the two capabilities the API does not expose (context / max-output).
Mirrors ``ziro.llm.providers.anthropic.catalog`` (live fetch + disk cache + a
``_FALLBACK`` table), swapping in OpenAI's endpoint/auth header."""

from __future__ import annotations

import json
import os
import time
from typing import Literal

from ziro.core.paths import resolve_user_data_dir
from ziro.secrets import get_secret

# Documented FALLBACK — context/max are not reliably in every /v1/models entry.
# model id -> (context_length, max_output_tokens). Update as OpenAI ships models.
_FALLBACK: dict[str, tuple[int, int]] = {
    "gpt-4o": (128_000, 16_384),
    "gpt-4o-mini": (128_000, 16_384),
    "gpt-4.1": (1_047_576, 32_768),
    "o3": (200_000, 100_000),
    "o3-mini": (200_000, 100_000),
}
_DEFAULT_CTX = 128_000
_DEFAULT_MAX_OUT = 16_384

_CACHE_PATH = resolve_user_data_dir() / "openai_model_catalog.json"
_CACHE_TTL_S = 24 * 3600
_MODELS: list[str] | None = None  # process cache; None = not yet loaded


def _fetch_models() -> list[str]:
    """Fetch the live model id list from OpenAI (needs a key). Network-guarded."""
    try:
        import httpx

        key = get_secret("OPENAI_API_KEY")
        if not key:
            return []
        resp = httpx.get(
            "https://api.openai.com/v1/models",
            headers={"Authorization": f"Bearer {key}"},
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
        return list(json.loads(_CACHE_PATH.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001
        return None


def _write_disk(models: list[str]) -> None:
    try:
        _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _CACHE_PATH.write_text(json.dumps(models), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def list_model_ids() -> list[str]:
    """Sorted OpenAI model ids — disk-cached (24h), live fetch on miss, and the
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


def get_context_length(model: str) -> int:
    return _FALLBACK.get(model, (_DEFAULT_CTX, 0))[0]


def get_max_completion_tokens(model: str) -> int:
    return _FALLBACK.get(model, (0, _DEFAULT_MAX_OUT))[1] or _DEFAULT_MAX_OUT


def supports_parameter(model: str, parameter: str) -> bool:
    # OpenAI chat models accept these; o-series reasoning is handled by the
    # adapter's kwargs gating (reasoning_effort).
    return parameter in {"max_completion_tokens", "temperature", "reasoning", "tools", "tool_choice"}


def input_modalities(model: str) -> frozenset[str]:
    mods = {"text"}
    if model.startswith(("gpt-4o", "gpt-4.1", "gpt-5", "o3", "o4")):
        mods |= {"image", "file"}
    if "audio" in model:
        mods.add("audio")
    return frozenset(mods)


class OpenAICapabilities:
    """Implements ``ziro.llm.models.CapabilitySource``."""

    answers_from: Literal["catalog", "fallback"] = "fallback"

    def list_models(self) -> list[str]:
        return list_model_ids()

    def context_length(self, model: str) -> int | None:
        return get_context_length(model)

    def max_completion_tokens(self, model: str) -> int | None:
        return get_max_completion_tokens(model)

    def supports_parameter(self, model: str, parameter: str) -> bool | None:
        return supports_parameter(model, parameter)

    def input_modalities(self, model: str) -> frozenset[str] | None:
        return input_modalities(model)


CAPABILITIES = OpenAICapabilities()
