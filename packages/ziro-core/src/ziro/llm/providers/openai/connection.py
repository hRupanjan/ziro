"""OpenAI connection resolver: env → ``Connection`` at call time."""

from __future__ import annotations

import os

from ziro.llm.models import Connection
from ziro.secrets import SecretStore, get_secret


class OpenAIConnection:
    """Resolves the OpenAI ``Connection`` from env on each call, mirroring
    ``OpenRouterConnection`` — an in-session key/base-url change is picked up on
    the next (re)build. ``base_url`` is optional (native OpenAI needs none; a
    custom-provider Task later in this chain reuses this for OpenAI-compatible
    endpoints)."""

    def resolve(self, secret_store: SecretStore | None = None) -> Connection:
        return Connection(
            api_key=get_secret("OPENAI_API_KEY", secret_store),
            base_url=os.getenv("OPENAI_BASE_URL") or None,
            headers={},
        )
