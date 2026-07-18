"""The native OpenAI provider — registered and selectable.

``PROVIDER`` is wired into ``ziro.llm.registry._PROVIDERS`` and backed by
``OpenAIAdapter`` over ``langchain_openai.ChatOpenAI``. The adapter is
referenced through a lazy ``adapter_loader`` thunk (not imported at module
top), so importing this package for its ``catalog``/``connection`` stays
torch-free — only ``build_adapter`` calls the loader.
"""

from __future__ import annotations

from ziro.llm.models import ProviderSpec
from ziro.llm.providers.openai.catalog import CAPABILITIES
from ziro.llm.providers.openai.connection import OpenAIConnection


def _load_adapter() -> type:
    from ziro.llm.providers.openai.adapter import OpenAIAdapter

    return OpenAIAdapter


PROVIDER = ProviderSpec(
    name="openai",
    adapter_loader=_load_adapter,
    capabilities=CAPABILITIES,
    connection=OpenAIConnection(),
    stub=False,
)
