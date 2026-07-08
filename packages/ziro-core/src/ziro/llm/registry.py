"""Central LLM provider registry: provider name → ``ProviderSpec``.

The one place that knows every provider. Adding a provider is: write its folder
under ``ziro/llm/providers/<name>/`` and add one line to ``_PROVIDERS``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ziro.llm.models import GenParams, ProviderSpec
from ziro.llm.providers import openrouter

if TYPE_CHECKING:
    # Annotation-only here — importing the ABC pulls langchain_core (→ transformers
    # → torch). Keeping it out of the runtime import path is what makes reading the
    # registry / capability facade torch-free; only build_adapter loads an adapter.
    from ziro.core.retry import RetryConfig
    from ziro.llm.adapter import LLMAdapter

# from ziro.llm.providers import anthropic  # inert scaffold — uncomment + wire to enable

DEFAULT_PROVIDER = "openrouter"

_PROVIDERS: dict[str, ProviderSpec] = {
    "openrouter": openrouter.PROVIDER,
    # "anthropic": anthropic.PROVIDER,  # uncomment + wire when the SDK adapter is implemented
}


def get_provider(provider: str | None) -> ProviderSpec:
    """Resolve a provider descriptor. ``None`` → ``DEFAULT_PROVIDER``. Unknown
    provider fails fast — no silent fallback to a different provider."""
    resolved = provider or DEFAULT_PROVIDER
    spec = _PROVIDERS.get(resolved)
    if spec is None:
        raise ValueError(
            f"Unknown LLM provider '{resolved}'. Available: {sorted(_PROVIDERS)}"
        )
    return spec


def available_providers() -> list[str]:
    """Sorted names of registered, non-stub providers (for the provider picker).
    Torch-free — reads _PROVIDERS, never builds an adapter."""
    return sorted(name for name, spec in _PROVIDERS.items() if not spec.stub)


def build_adapter(
    provider: str | None,
    *,
    model: str,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
    temperature: float | None = None,
    retry_cfg: RetryConfig | None = None,
) -> LLMAdapter:
    """Build the adapter for ``provider`` — resolve its connection from the
    provider's own resolver, then hand the adapter a clean ``Connection`` +
    ``GenParams``."""
    spec = get_provider(provider)
    conn = spec.connection.resolve()
    params = GenParams(
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
        temperature=temperature,
    )
    return spec.adapter_loader().build(
        model=model, connection=conn, params=params, retry_cfg=retry_cfg
    )
