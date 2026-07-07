"""OpenRouter capability source — the ``CapabilitySource`` adapter over the
low-level ``ziro.llm.openrouter_catalog`` client (the ``/models`` fetch + cache).

The client stays in ``ziro.llm.openrouter_catalog`` (it is monkeypatched by the
existing catalog/compaction/startup tests); this thin wrapper implements the
provider-neutral protocol by delegating to it at call time, so a patch on the
client's globals is observed here transparently.
"""

from __future__ import annotations

from ziro.llm import openrouter_catalog as _client


class OpenRouterCapabilities:
    """Implements ``ziro.llm.models.CapabilitySource`` for OpenRouter."""

    def list_models(self) -> list[str]:
        return _client.list_model_ids()

    def context_length(self, model: str) -> int | None:
        return _client.get_context_length(model)

    def max_completion_tokens(self, model: str) -> int | None:
        return _client.get_max_completion_tokens(model)

    def supports_parameter(self, model: str, parameter: str) -> bool | None:
        return _client.supports_parameter(model, parameter)

    def supports_multimodal(self, model: str) -> bool | None:
        return _client.supports_multimodal(model)


CAPABILITIES = OpenRouterCapabilities()
