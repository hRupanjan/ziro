"""The OpenRouter provider descriptor — bundles the adapter, capability source,
and connection resolver into one ``ProviderSpec`` for the registry."""

from __future__ import annotations

from ziro.llm.models import ProviderSpec
from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter
from ziro.llm.providers.openrouter.catalog import CAPABILITIES
from ziro.llm.providers.openrouter.connection import OpenRouterConnection

PROVIDER = ProviderSpec(
    name="openrouter",
    adapter_cls=OpenrouterAdapter,
    capabilities=CAPABILITIES,
    connection=OpenRouterConnection(),
)
