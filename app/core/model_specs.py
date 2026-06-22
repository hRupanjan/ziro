"""Per-model capability lookup from the OpenRouter ``/models`` catalog.

Single source of truth for the model metadata the rest of the app needs to size
requests honestly:

- ``context_length`` — the input+output window (drives compaction triggers).
- ``max_completion_tokens`` — the provider's hard ceiling on a single reply
  (drives the output reservation + the ``max_tokens`` we send the LLM).
- ``supported_parameters`` — which request params the model accepts (so we never
  send ``reasoning``/``max_tokens`` to a model that rejects them).

The whole catalog is fetched **once per process** in a single round-trip and
cached, so per-model lookups are free. Every network path is guarded: any
failure (no key, offline, malformed payload) leaves the cache empty and callers
fall back to their own defaults — resolution must never crash a build or a turn.
"""

from __future__ import annotations

from dataclasses import dataclass

from loguru import logger


@dataclass(frozen=True)
class ModelSpec:
    """Capabilities for a single OpenRouter model id."""

    id: str
    context_length: int | None
    max_completion_tokens: int | None
    supported_parameters: frozenset[str]


# Process-wide catalog cache. ``None`` = not yet fetched; ``{}`` = fetch ran but
# produced nothing (offline / error) — we don't retry on every lookup, the first
# attempt's outcome stands for the process lifetime.
_CATALOG: dict[str, ModelSpec] | None = None


def _parse_entry(entry: dict) -> ModelSpec | None:
    """Build a ModelSpec from one ``/models`` payload entry (defensive)."""
    model_id = entry.get("id")
    if not isinstance(model_id, str) or not model_id:
        return None

    # ``context_length`` lives at the top level; the per-provider block carries
    # ``max_completion_tokens`` (and a sometimes-stricter context_length).
    top_provider = entry.get("top_provider") or {}

    def _pos_int(*candidates: object) -> int | None:
        for c in candidates:
            if isinstance(c, int) and c > 0:
                return c
        return None

    context_length = _pos_int(
        top_provider.get("context_length"), entry.get("context_length")
    )
    max_completion = _pos_int(
        top_provider.get("max_completion_tokens"), entry.get("max_completion_tokens")
    )
    params = entry.get("supported_parameters")
    supported = frozenset(p for p in params if isinstance(p, str)) if isinstance(params, list) else frozenset()

    return ModelSpec(
        id=model_id,
        context_length=context_length,
        max_completion_tokens=max_completion,
        supported_parameters=supported,
    )


def _fetch_catalog() -> dict[str, ModelSpec]:
    """Fetch + parse the full OpenRouter model catalog (one round-trip)."""
    catalog: dict[str, ModelSpec] = {}
    try:
        import httpx

        from app.core.config import OPENROUTER_BASE_URL

        resp = httpx.get(f"{OPENROUTER_BASE_URL}/models", timeout=10.0)
        resp.raise_for_status()
        for entry in resp.json().get("data", []):
            if not isinstance(entry, dict):
                continue
            spec = _parse_entry(entry)
            if spec is not None:
                catalog[spec.id] = spec
    except Exception as exc:  # noqa: BLE001 — never let a lookup break a build/turn
        logger.debug("OpenRouter model catalog fetch failed: {}", exc)
    return catalog


def _catalog() -> dict[str, ModelSpec]:
    global _CATALOG
    if _CATALOG is None:
        _CATALOG = _fetch_catalog()
    return _CATALOG


def get_model_spec(model: str | None) -> ModelSpec | None:
    """Return the cached spec for ``model``, or ``None`` if unknown/unavailable."""
    if not model:
        return None
    return _catalog().get(model)


def get_context_length(model: str | None) -> int | None:
    spec = get_model_spec(model)
    return spec.context_length if spec else None


def get_max_completion_tokens(model: str | None) -> int | None:
    spec = get_model_spec(model)
    return spec.max_completion_tokens if spec else None


def supports_parameter(model: str | None, parameter: str) -> bool | None:
    """Whether ``model`` accepts ``parameter``.

    Returns ``None`` when the model is unknown (catalog miss / offline) so callers
    can stay permissive — we assume support rather than silently dropping a param
    we can't verify against.
    """
    spec = get_model_spec(model)
    if spec is None or not spec.supported_parameters:
        return None
    return parameter in spec.supported_parameters


def reset_cache() -> None:
    """Drop the cached catalog (tests + long-lived processes that swap keys)."""
    global _CATALOG
    _CATALOG = None
