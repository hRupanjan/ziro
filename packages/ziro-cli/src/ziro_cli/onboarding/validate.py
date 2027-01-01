"""F28: live provider key check for the setup and settings forms that do not use ``login`` yet."""
from __future__ import annotations

import httpx

from ziro.llm.catalog import CATALOG
from ziro_cli.onboarding.login import check_sign_in


async def check_provider_key(
    provider: str, key: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> str:
    """``ok`` | ``invalid`` (the provider refused it) | ``network`` (not checked: may be saved anyway)."""
    builtin = {row.id: row for row in CATALOG if row.builtin}
    result = await check_sign_in(builtin.get(provider, builtin["openrouter"]), key=key, transport=transport)
    return "ok" if result.ok else "network" if result.save == "on_repeat" else "invalid"
