"""F28 — live provider key check for the wizard/settings forms."""
from __future__ import annotations

import httpx

# provider → (url, header-builder). A 2xx = ok, any other HTTP status = invalid,
# a transport failure = network (the caller offers save-anyway).
_CHECK = {
    "openrouter": (
        "https://openrouter.ai/api/v1/key",
        lambda key: {"Authorization": f"Bearer {key}"},
    ),
    "anthropic": (
        "https://api.anthropic.com/v1/models",
        lambda key: {"x-api-key": key, "anthropic-version": "2023-06-01"},
    ),
    "openai": (
        "https://api.openai.com/v1/models",
        lambda key: {"Authorization": f"Bearer {key}"},
    ),
}


async def check_provider_key(
    provider: str, key: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> str:
    """``ok`` (2xx) | ``invalid`` (HTTP error status) | ``network`` (transport fail)."""
    url, headers = _CHECK.get(provider, _CHECK["openrouter"])
    try:
        async with httpx.AsyncClient(transport=transport, timeout=8.0) as client:
            r = await client.get(url, headers=headers(key))
    except httpx.HTTPError:
        return "network"
    return "ok" if r.is_success else "invalid"


async def check_openrouter_key(
    key: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> str:
    """Back-compat wrapper for the OpenRouter-specific check."""
    return await check_provider_key("openrouter", key, transport=transport)
