"""The Anthropic provider — INERT reference scaffold, NOT registered.

``PROVIDER`` is defined so a developer sees the full shape, but it is deliberately
absent from ``ziro.llm.registry._PROVIDERS`` (that line is commented). To enable:
implement ``adapter.py``'s WIRE HERE markers, set ``stub=False`` below, and
uncomment the registry line in ``ziro.llm.registry``.
"""

from __future__ import annotations

from ziro.llm.models import ProviderSpec
from ziro.llm.providers.anthropic.catalog import AnthropicCapabilities
from ziro.llm.providers.anthropic.connection import AnthropicConnection


def _load_adapter() -> type:
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter

    return AnthropicAdapter


PROVIDER = ProviderSpec(
    name="anthropic",
    adapter_loader=_load_adapter,
    capabilities=AnthropicCapabilities(),
    connection=AnthropicConnection(),
    stub=True,
)
