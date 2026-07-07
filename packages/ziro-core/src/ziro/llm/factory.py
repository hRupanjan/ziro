"""Provider registry: resolves a provider name to an LLMAdapter implementation."""

from __future__ import annotations

from ziro.core.retry import RetryConfig
from ziro.llm.adapter import LLMAdapter
from ziro.llm.openrouter_adapter import OpenrouterAdapter

DEFAULT_PROVIDER = "openrouter"

_ADAPTERS: dict[str, type[LLMAdapter]] = {
    "openrouter": OpenrouterAdapter,
}


def build_adapter(
    provider: str | None,
    *,
    model: str,
    api_key: str,
    base_url: str,
    headers: dict[str, str] | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
    temperature: float | None = None,
    retry_cfg: RetryConfig | None = None,
) -> LLMAdapter:
    """Build the adapter for ``provider`` (``None`` → ``DEFAULT_PROVIDER``).

    Unknown provider fails fast (``ValueError``) — no silent fallback to a
    different provider than the one requested.
    """
    resolved = provider or DEFAULT_PROVIDER
    cls = _ADAPTERS.get(resolved)
    if cls is None:
        raise ValueError(
            f"Unknown LLM provider '{resolved}'. Available: {sorted(_ADAPTERS)}"
        )
    from ziro.llm.models import Connection, GenParams

    conn = Connection(api_key=api_key, base_url=base_url, headers=headers or {})
    params = GenParams(
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
        temperature=temperature,
    )
    return cls.build(model=model, connection=conn, params=params, retry_cfg=retry_cfg)
