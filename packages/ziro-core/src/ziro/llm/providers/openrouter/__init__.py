"""The OpenRouter provider descriptor — bundles the adapter, capability source,
and connection resolver into one ``ProviderSpec`` for the registry.

The adapter is referenced through a lazy ``adapter_loader`` thunk (not imported at
module top), so importing this package — e.g. for its ``catalog`` (a torch-free
model-list / capability read) — does NOT drag in ``adapter.py``'s heavy
``langchain_openai`` import. Only ``build_adapter`` calls the loader."""

from __future__ import annotations

from ziro.llm.models import ProviderSpec
from ziro.llm.providers.openrouter.catalog import CAPABILITIES
from ziro.llm.providers.openrouter.connection import OpenRouterConnection


def _load_adapter() -> type:
    from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter

    return OpenrouterAdapter


PROVIDER = ProviderSpec(
    name="openrouter",
    adapter_loader=_load_adapter,
    capabilities=CAPABILITIES,
    connection=OpenRouterConnection(),
)
