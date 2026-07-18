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


def supports_multimodal(model: str | None, provider: str | None = None) -> bool | None:
    if not model:
        return None
    return _caps(provider).supports_multimodal(model)
