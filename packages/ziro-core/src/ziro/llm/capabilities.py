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
