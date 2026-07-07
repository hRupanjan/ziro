"""Central LLM provider registry: provider name → ``ProviderSpec``.

The one place that knows every provider. Adding a provider is: write its folder
under ``ziro/llm/providers/<name>/`` and add one line to ``_PROVIDERS``.
"""

from __future__ import annotations

from ziro.core.retry import RetryConfig
from ziro.llm.adapter import LLMAdapter
from ziro.llm.models import GenParams, ProviderSpec
from ziro.llm.providers import openrouter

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
    return spec.adapter_cls.build(
        model=model, connection=conn, params=params, retry_cfg=retry_cfg
    )
