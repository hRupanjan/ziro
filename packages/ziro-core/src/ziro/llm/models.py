"""Normalized provider contracts — the shapes every LLM provider fills in.

A provider is described by one ``ProviderSpec`` (its adapter class, capability
source, and connection resolver), stored in ``ziro.llm.registry``. These are the
only "fill-in-the-blanks" a new provider implements; nothing else in the codebase
changes to add one.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from ziro.secrets import SecretStore
    from ziro.llm.adapter import LLMAdapter


@dataclass(frozen=True)
class Connection:
    """Resolved connection details for one provider call."""

    api_key: str
    base_url: str | None = None  # None for native SDKs that take no base_url
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class GenParams:
    """Provider-neutral generation parameters (gated per-model by the adapter)."""

    max_tokens: int | None = None
    reasoning_effort: str | None = None
    temperature: float | None = None


@runtime_checkable
class ConnectionResolver(Protocol):
    """Resolves a provider's ``Connection`` at call time. Its key comes from ``secret_store`` (the
    agent's, passed by the host) or, when None, from the process default store."""

    def resolve(self, secret_store: "SecretStore | None" = None) -> Connection: ...


@runtime_checkable
class CapabilitySource(Protocol):
    """Per-provider capability lookups, sourced LIVE from the provider's own
    authoritative source (see the design spec's "Live source of truth").

    A source may set a class attribute ``answers_from`` (``"catalog"`` or
    ``"fallback"``, default ``"fallback"``); read it with ``getattr``."""

    def list_models(self) -> list[str]: ...  # the provider's own model list, live
    def context_length(self, model: str) -> int | None: ...
    def max_completion_tokens(self, model: str) -> int | None: ...
    def supports_parameter(self, model: str, parameter: str) -> bool | None: ...
    def input_modalities(self, model: str) -> frozenset[str] | None: ...


class GatedSource(CapabilitySource, Protocol):
    """A source that knows its models well enough to decide what an adapter may send."""

    def efforts(self, model: str) -> frozenset[str]: ...  # thinking levels the model takes; empty: none, or unknown
    def thinks_by_default(self, model: str) -> bool: ...


@dataclass(frozen=True)
class ProviderSpec:
    """Everything the registry needs to build and describe one provider.

    ``adapter_loader`` is a thunk that imports and returns the adapter class on
    demand, NOT the class itself — so constructing/reading a ``ProviderSpec`` (and
    therefore every capability/registry lookup through the facade) stays free of
    the adapter's heavy provider-SDK imports. Only ``build_adapter`` calls the
    loader, so importing an LLM SDK (e.g. ``langchain_openai`` → torch) happens
    exactly when a turn actually builds an adapter, never when reading a model's
    capabilities.

    ``gate`` is set when the provider has a model list of its own that the adapter must
    follow. None: the adapter keeps its native rules."""

    name: str
    adapter_loader: Callable[[], type["LLMAdapter"]]
    capabilities: CapabilitySource
    connection: ConnectionResolver
    stub: bool = False
    gate: GatedSource | None = None
