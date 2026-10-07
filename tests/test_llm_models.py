"""Tests for the normalized provider contracts."""

from __future__ import annotations

from ziro.llm.models import (
    CapabilitySource,
    Connection,
    ConnectionResolver,
    GenParams,
    ProviderSpec,
)


def test_connection_defaults():
    c = Connection(api_key="k")
    assert c.api_key == "k"
    assert c.base_url is None
    assert c.headers == {}


def test_genparams_defaults():
    p = GenParams()
    assert (p.max_tokens, p.reasoning_effort, p.temperature) == (None, None, None)


class _Caps:
    def list_models(self): return ["a", "b"]
    def context_length(self, model): return 1
    def max_completion_tokens(self, model): return 2
    def supports_parameter(self, model, parameter): return True
    def input_modalities(self, model): return frozenset({"text"})


class _Conn:
    def resolve(self): return Connection(api_key="k")


def test_provider_spec_fields_and_structural_protocols():
    class _Adapter: ...

    spec = ProviderSpec(
        name="x", adapter_loader=lambda: _Adapter, capabilities=_Caps(), connection=_Conn()
    )
    assert spec.name == "x"
    assert spec.adapter_loader() is _Adapter
    assert spec.stub is False
    # Protocols are structural (runtime_checkable):
    assert isinstance(_Caps(), CapabilitySource)
    assert isinstance(_Conn(), ConnectionResolver)
