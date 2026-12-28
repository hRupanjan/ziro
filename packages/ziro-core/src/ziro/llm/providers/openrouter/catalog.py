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

import json
import os
import threading
import time
from dataclasses import dataclass
from typing import Literal

from loguru import logger

from ziro.core.paths import resolve_user_data_dir

# F24: persist the catalog to disk so a cold start is served from cache (no network
# on the critical path). Specs change rarely, so a daily refresh is ample. The
# catalog is a global OpenRouter cache → per-user (~/.ziro), not per-project.
_CATALOG_PATH = resolve_user_data_dir() / "model_catalog.json"
_CATALOG_TTL_S = 24 * 3600


@dataclass(frozen=True)
class ModelSpec:
    """Capabilities for a single OpenRouter model id."""

    id: str
    context_length: int | None
    max_completion_tokens: int | None
    supported_parameters: frozenset[str]
    input_modalities: frozenset[str] = frozenset()
    provider: str = ""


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

    # ``architecture.input_modalities`` lists accepted input kinds (e.g.
    # ["text", "image"]); used to gate multimodal input definitively.
    architecture = entry.get("architecture") or {}
    modalities = architecture.get("input_modalities")
    input_modalities = (
        frozenset(m for m in modalities if isinstance(m, str))
        if isinstance(modalities, list)
        else frozenset()
    )

    provider = model_id.split("/", 1)[0] if "/" in model_id else ""

    return ModelSpec(
        id=model_id,
        context_length=context_length,
        max_completion_tokens=max_completion,
        supported_parameters=supported,
        input_modalities=input_modalities,
        provider=provider,
    )


def _fetch_catalog() -> dict[str, ModelSpec]:
    """Fetch + parse the full OpenRouter model catalog (one round-trip)."""
    catalog: dict[str, ModelSpec] = {}
    try:
        import httpx

        from ziro.core.config import OPENROUTER_BASE_URL

        resp = httpx.get(f"{OPENROUTER_BASE_URL}/models", timeout=5.0)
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


def _spec_to_dict(spec: ModelSpec) -> dict:
    """JSON-serialisable form of a ModelSpec (frozensets → sorted lists)."""
    return {
        "id": spec.id,
        "context_length": spec.context_length,
        "max_completion_tokens": spec.max_completion_tokens,
        "supported_parameters": sorted(spec.supported_parameters),
        "input_modalities": sorted(spec.input_modalities),
        "provider": spec.provider,
    }


def _spec_from_dict(d: dict) -> ModelSpec:
    model_id = d["id"]
    provider = d.get("provider")
    if not provider:
        provider = model_id.split("/", 1)[0] if "/" in model_id else ""
    return ModelSpec(
        id=model_id,
        context_length=d.get("context_length"),
        max_completion_tokens=d.get("max_completion_tokens"),
        supported_parameters=frozenset(d.get("supported_parameters") or []),
        input_modalities=frozenset(d.get("input_modalities") or []),
        provider=provider,
    )


def _read_disk_catalog() -> dict[str, ModelSpec] | None:
    """The disk-cached catalog if present and younger than the TTL, else None."""
    try:
        mtime = os.path.getmtime(_CATALOG_PATH)
    except OSError:
        return None
    if (time.time() - mtime) > _CATALOG_TTL_S:
        return None  # stale → refetch
    return _load_disk_catalog()


def _load_disk_catalog() -> dict[str, ModelSpec] | None:
    """The disk-cached catalog whatever its age, or None when there is none to read."""
    try:
        raw = json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))
        return {mid: _spec_from_dict(d) for mid, d in raw.items()}
    except Exception as exc:  # noqa: BLE001 — corrupt/partial cache → refetch
        logger.debug("model catalog cache unreadable; refetching: {}", exc)
        return None


def _write_disk_catalog(catalog: dict[str, ModelSpec]) -> None:
    """Best-effort persist; a write failure never breaks a build or a turn."""
    try:
        _CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {mid: _spec_to_dict(s) for mid, s in catalog.items()}
        _CATALOG_PATH.write_text(json.dumps(payload), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.debug("model catalog cache write failed: {}", exc)


def _refresh_catalog() -> None:
    global _CATALOG
    fresh = _fetch_catalog()
    if fresh:  # only persist a non-empty fetch (don't cache an outage)
        _CATALOG = fresh
        _write_disk_catalog(fresh)


def _catalog() -> dict[str, ModelSpec]:
    global _CATALOG
    if _CATALOG is None:
        disk = _read_disk_catalog()
        if disk is not None:
            _CATALOG = disk
        elif stale := _load_disk_catalog():
            # A build or a model switch waits for this lookup, so yesterday's list answers now and today's
            # replaces it when it arrives. Offline, the old list stays: better than knowing no model at all.
            _CATALOG = stale
            threading.Thread(target=_refresh_catalog, daemon=True, name="ziro-model-catalog").start()
        else:
            _CATALOG = {}
            _refresh_catalog()
    return _CATALOG


def list_model_ids(provider: str | None = None) -> list[str]:
    """Sorted OpenRouter model ids from the cached catalog (empty if offline).

    ``provider`` optionally filters to one vendor (the ``vendor/slug`` prefix
    of the model id, e.g. ``"anthropic"``) — see ``list_providers()`` to
    discover valid values. ``None`` (default) returns every id, unchanged
    from prior behavior. Note ``provider=""`` is a filter, not "no filter" —
    it selects only ids with no ``/`` prefix.
    """
    specs = _catalog().values()
    if provider is not None:
        return sorted(s.id for s in specs if s.provider == provider)
    return sorted(s.id for s in specs)


def list_providers() -> list[str]:
    """Sorted distinct vendor prefixes currently in the cached catalog."""
    return sorted({s.provider for s in _catalog().values() if s.provider})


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


def input_modalities(model: str | None) -> frozenset[str] | None:
    """Catalog ``architecture.input_modalities``; an ``image_url`` request param
    also implies image. ``None`` when the model is unknown or undescribed."""
    spec = get_model_spec(model)
    if spec is None:
        return None
    mods = set(spec.input_modalities)
    if "image_url" in spec.supported_parameters:
        mods.add("image")
    return frozenset(mods) or None


def reset_cache() -> None:
    """Drop the cached catalog (tests + long-lived processes that swap keys)."""
    global _CATALOG
    _CATALOG = None


class OpenRouterCapabilities:
    """The OpenRouter ``CapabilitySource`` (see ``ziro.llm.models``), backed by the
    ``/models`` catalog client above. The methods call the module-level functions
    directly (same module), so a monkeypatch on any of them — or on ``_CATALOG`` —
    is observed here transparently."""

    answers_from: Literal["catalog", "fallback"] = "catalog"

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


CAPABILITIES = OpenRouterCapabilities()
