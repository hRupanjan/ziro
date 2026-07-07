"""The OpenRouter CapabilitySource delegates to the low-level catalog client."""

from __future__ import annotations

import pytest

from ziro.llm.providers.openrouter import catalog as client
from ziro.llm.providers.openrouter.catalog import ModelSpec
from ziro.llm.providers.openrouter.catalog import CAPABILITIES


@pytest.fixture(autouse=True)
def _seed(monkeypatch):
    # Delegation must observe monkeypatches on the low-level client's globals.
    monkeypatch.setattr(
        client,
        "_CATALOG",
        {"m": ModelSpec("m", 128000, 4096, frozenset({"max_tokens", "image_url"}))},
    )


def test_delegates_context_length():
    assert CAPABILITIES.context_length("m") == 128000


def test_delegates_max_completion_tokens():
    assert CAPABILITIES.max_completion_tokens("m") == 4096


def test_delegates_supports_parameter():
    assert CAPABILITIES.supports_parameter("m", "max_tokens") is True
    assert CAPABILITIES.supports_parameter("m", "reasoning") is False


def test_delegates_supports_multimodal():
    assert CAPABILITIES.supports_multimodal("m") is True


def test_delegates_list_models():
    # list_models() is the provider's own live model list (here, the seeded catalog).
    assert CAPABILITIES.list_models() == ["m"]
