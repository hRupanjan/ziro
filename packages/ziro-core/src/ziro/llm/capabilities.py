"""Provider-neutral capability facade.

Dispatches per-model capability lookups to the active provider's
``CapabilitySource``. Provider-neutral consumers (compaction, attachments) call
these instead of importing any provider module. ``provider=None`` → the default
provider, so a single-provider deployment is byte-identical to before this facade
existed.

The registry is imported lazily inside each function to avoid an import cycle
(registry → providers → catalog).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal


def _caps(provider: str | None):
    from ziro.llm.registry import get_provider

    return get_provider(provider).capabilities


def provider_of_model(model: str) -> str | None:
    """Infer which provider owns a model id — the coupling backstop.

    A deterministic, offline heuristic (NOT a catalog call): OpenRouter ids are
    ``vendor/slug``; native Anthropic ids start with ``claude``; native OpenAI
    ids start with ``gpt-`` or the ``o<N>`` reasoning-model prefixes (checked
    BEFORE the ``"/" in id`` → openrouter rule, so ``gpt-4o`` is never misread
    as an openrouter vendor/slug id — OpenAI ids never contain a slash).
    Unknown ids return ``None`` (the caller keeps the explicit choice / falls
    back to a default). Extend per provider as new native providers land."""
    if not model:
        return None
    lowered = model.lower()
    if lowered.startswith(("gpt-", "o1", "o3", "o4")):
        return "openai"
    if "/" in model:
        return "openrouter"
    if lowered.startswith("claude"):
        return "anthropic"
    return None


def model_owner(model: str, active: str) -> str:
    """Only native providers use the model name to switch hosts."""
    from ziro.llm.catalog import catalog_entry
    from ziro.llm.model_tiers import TIER_TOKENS

    entry = catalog_entry(active)
    if entry and entry.builtin and model not in TIER_TOKENS:
        return provider_of_model(model) or active
    return active


def list_models(provider: str | None = None) -> list[str]:
    """The active provider's own model list, live from its source."""
    return _caps(provider).list_models()


def get_context_length(model: str | None, provider: str | None = None) -> int | None:
    if not model:
        return None
    return _caps(provider).context_length(model)


def get_max_completion_tokens(
    model: str | None, provider: str | None = None
) -> int | None:
    if not model:
        return None
    return _caps(provider).max_completion_tokens(model)


def supports_parameter(
    model: str | None, parameter: str, provider: str | None = None
) -> bool | None:
    if not model:
        return None
    return _caps(provider).supports_parameter(model, parameter)


def provider_name(provider: str | None) -> str:
    """``provider`` with ``None`` resolved to the default provider's name."""
    if provider:
        return provider
    from ziro.llm.registry import get_provider

    return get_provider(None).name


_ALL_KINDS = frozenset({"text", "image", "audio", "video", "file"})
# (thread, provider, model, kind) the provider rejected (400/422 with media).
# Per thread: one bad file must not disable media for every later thread of a
# long-lived process (queue WorkerPool, run_scenarios).
_REJECTED: set[tuple[str | None, str, str, str]] = set()


def mark_rejected(
    model: str, provider: str | None, kinds: set[str], thread: str | None = None
) -> None:
    p = provider_name(provider)
    _REJECTED.update((thread, p, model, k) for k in kinds)


def effort_rejected(model: str, provider: str | None, level: str) -> bool:
    return (None, provider_name(provider), model, f"effort:{level}") in _REJECTED


def reset_rejections(thread: str | None = None) -> None:
    """Forget rejections for ``thread``, or all of them when ``None``."""
    if thread is None:
        _REJECTED.clear()
    else:
        _REJECTED.difference_update({r for r in _REJECTED if r[0] == thread})


def input_modalities(
    model: str | None, provider: str | None = None, thread: str | None = None
) -> frozenset[str] | None:
    """Input kinds ``model`` accepts, or ``None`` when unknown (callers stay
    permissive). Kinds the provider rejected on ``thread`` are subtracted."""
    if not model:
        return None
    mods = _caps(provider).input_modalities(model)
    key = (thread, provider_name(provider), model) if _REJECTED else None
    rejected = {k for (t, p, m, k) in _REJECTED if (t, p, m) == key}
    if rejected:
        return (mods if mods is not None else _ALL_KINDS) - rejected
    return mods


Cap = bool | None  # None = unknown
Source = Literal["catalog", "fallback", "override", "runtime"]


@dataclass(frozen=True)
class ModelCapabilities:
    """What ``model`` can do on one provider, with where each field came from."""

    vision: Cap
    reasoning: Cap
    tools: Cap
    long_context: Cap
    context_length: int | None
    max_output: int | None
    sources: Mapping[str, Source]  # field name -> where the value came from


def model_capabilities(
    model: str, provider: str | None = None, thread: str | None = None
) -> ModelCapabilities:
    """The capability record for ``model``: the provider's source, then
    ``models.yaml`` overrides, then this thread's media rejections (which only
    narrow). Computed on demand; the catalogs underneath are cached."""
    from ziro.core.config import load_models_config
    from ziro.llm.custom import CustomCapabilities

    src = _caps(provider)
    p = provider_name(provider)
    cfg = load_models_config()
    base: Source = getattr(src, "answers_from", "fallback")
    sources: dict[str, Source] = dict.fromkeys(
        ("vision", "reasoning", "tools", "long_context", "context_length", "max_output"), base
    )
    reasoning: Cap = None
    tools: Cap = None
    ctx: int | None = None
    max_out: int | None = None
    if isinstance(src, CustomCapabilities):
        # Its other answers are permissive send defaults, not knowledge.
        mods = src.declared_modalities()
    else:
        mods = src.input_modalities(model)
        reasoning = src.supports_parameter(model, "reasoning")
        tools = src.supports_parameter(model, "tools")
        ctx = src.context_length(model)
        max_out = src.max_completion_tokens(model)
    vision: Cap = None if mods is None else "image" in mods

    over = cfg.capabilities.get(p, {}).get(model, {})

    def flag(name: str, value: Cap) -> Cap:
        if isinstance(over.get(name), bool):
            sources[name] = "override"
            return bool(over[name])
        return value

    def count(name: str, value: int | None) -> int | None:
        v = over.get(name)
        if isinstance(v, int) and not isinstance(v, bool):
            sources[name] = "override"
            return v
        return value

    vision = flag("vision", vision)
    reasoning = flag("reasoning", reasoning)
    tools = flag("tools", tools)
    ctx, max_out = count("context_length", ctx), count("max_output", max_out)
    sources["long_context"] = sources["context_length"]
    long_context = flag("long_context", None if ctx is None else ctx >= cfg.long_context_tokens)
    if thread is not None and (thread, p, model, "image") in _REJECTED:
        vision, sources["vision"] = False, "runtime"
    return ModelCapabilities(
        vision=vision,
        reasoning=reasoning,
        tools=tools,
        long_context=long_context,
        context_length=ctx,
        max_output=max_out,
        sources=sources,
    )
