"""The Anthropic provider — registered and selectable.

``PROVIDER`` is wired into ``ziro.llm.registry._PROVIDERS`` and backed by
``AnthropicAdapter`` over ``langchain_anthropic.ChatAnthropic``.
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
    stub=False,
)
