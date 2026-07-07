"""The Anthropic provider — INERT reference scaffold, NOT registered.

``PROVIDER`` is defined so a developer sees the full shape, but it is deliberately
absent from ``ziro.llm.registry._PROVIDERS`` (that line is commented). To enable:
implement ``adapter.py``'s WIRE HERE markers, set ``stub=False`` below, and
uncomment the registry line in ``ziro.llm.registry``.
"""

from __future__ import annotations

from ziro.llm.models import Connection, ProviderSpec
from ziro.llm.providers.anthropic.adapter import AnthropicAdapter
from ziro.llm.providers.anthropic.catalog import AnthropicCapabilities


class AnthropicConnection:
    """Reference resolver — reads ``ANTHROPIC_API_KEY`` (no base_url for the
    native SDK). Wired the same way as ``OpenRouterConnection`` when enabled."""

    def resolve(self) -> Connection:
        import os

        # WIRE HERE: confirm the env var name your deployment uses.
        return Connection(api_key=os.getenv("ANTHROPIC_API_KEY", ""), base_url=None)


PROVIDER = ProviderSpec(
    name="anthropic",
    adapter_cls=AnthropicAdapter,
    capabilities=AnthropicCapabilities(),
    connection=AnthropicConnection(),
    stub=True,
)
