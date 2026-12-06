"""OpenRouter connection resolver: env → ``Connection`` at call time."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ziro.llm.models import Connection

if TYPE_CHECKING:
    from ziro.secrets import SecretStore


class OpenRouterConnection:
    """Resolves the OpenRouter ``Connection`` from env on each call, so an
    in-session key/model change (F28 ``/settings``) is picked up on the next
    (re)build — mirrors the pre-registry ``get_api_key()`` call-time read."""

    def resolve(self, secret_store: "SecretStore | None" = None) -> Connection:
        from ziro.core.config import OPENROUTER_BASE_URL, OPENROUTER_HEADERS
        from ziro.secrets import get_secret

        return Connection(
            api_key=get_secret("OPENROUTER_API_KEY", secret_store),
            base_url=OPENROUTER_BASE_URL,
            headers=dict(OPENROUTER_HEADERS),
        )
