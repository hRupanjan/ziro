"""F28 — live OpenRouter key check for the wizard/settings forms."""
from __future__ import annotations

import httpx

KEY_CHECK_URL = "https://openrouter.ai/api/v1/key"


async def check_openrouter_key(
    key: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> str:
    """``ok`` (2xx) | ``invalid`` (any HTTP error status) | ``network``
    (transport failure — the caller offers save-anyway)."""
    try:
        async with httpx.AsyncClient(transport=transport, timeout=8.0) as client:
            r = await client.get(
                KEY_CHECK_URL, headers={"Authorization": f"Bearer {key}"}
            )
    except httpx.HTTPError:
        return "network"
    return "ok" if r.is_success else "invalid"
