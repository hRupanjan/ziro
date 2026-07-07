"""Per-provider connection resolvers: env → ``Connection`` at call time."""

from __future__ import annotations

from ziro.llm.models import Connection


class OpenRouterConnection:
    """Resolves the OpenRouter ``Connection`` from env on each call, so an
    in-session key/model change (F28 ``/settings``) is picked up on the next
    (re)build — mirrors the pre-registry ``get_api_key()`` call-time read."""

    def resolve(self) -> Connection:
        from ziro.core.config import (
            OPENROUTER_BASE_URL,
            OPENROUTER_HEADERS,
            get_api_key,
        )

        return Connection(
            api_key=get_api_key(),
            base_url=OPENROUTER_BASE_URL,
            headers=dict(OPENROUTER_HEADERS),
        )
