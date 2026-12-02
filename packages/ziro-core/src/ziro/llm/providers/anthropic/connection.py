"""Anthropic connection resolver — INERT reference (reads ``ANTHROPIC_API_KEY``,
no base_url for the native SDK). Mirrors ``OpenRouterConnection``'s call-time env
read; wire it up when the adapter is implemented."""

from __future__ import annotations

from ziro.llm.models import Connection
from ziro.secrets import get_secret


class AnthropicConnection:
    def resolve(self) -> Connection:
        import os

        # WIRE HERE: confirm the env var name your deployment uses.
        return Connection(api_key=get_secret("ANTHROPIC_API_KEY"), base_url=None)
