"""F28 — live provider key check for the wizard/settings forms."""
from __future__ import annotations

import httpx

from ziro.llm.catalog import CATALOG


def _bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _x_api_key(key: str) -> dict[str, str]:
    return {"x-api-key": key, "anthropic-version": "2023-06-01"}


# provider → (url, header-builder). A 2xx = ok, any other HTTP status = invalid,
# a transport failure = network (the caller offers save-anyway).
_CHECK = {
    row.id: (row.check, _x_api_key if row.style == "anthropic" else _bearer)
    for row in CATALOG if row.builtin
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
